import json
import os
import re
import time
from collections import defaultdict, deque

from flask import Flask, request, jsonify, send_from_directory
from google import genai
from google.genai import types

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024  # 8 MB upload limit

client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])

# Models in the order they are tried. The biggest free daily limits come first.
# Check each name in AI Studio and fix it here if it is not exactly right.
# You can also set GEMINI_MODELS on Render, with names separated by commas.
DEFAULT_MODELS = [
    'gemini-3.5-flash-lite',
    'gemini-3.1-flash-lite',
    'gemini-4-hydrogen',
    'gemini-3.8-flash',
    'gemini-3.6-flash',
]
MODELS = [m.strip() for m in os.environ.get('GEMINI_MODELS', ','.join(DEFAULT_MODELS)).split(',') if m.strip()]

MAX_PER_HOUR = 12   # photos per visitor per hour
DAILY_LIMIT = 400   # photos for the whole app per day
ALLOWED_TYPES = {'image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/heif'}

PROMPT = '''Look at this photo of food ingredients.
Return ONLY valid JSON, with no other text, in exactly this shape:
{
  "ingredients": ["item1", "item2"],
  "dishes": [
    {
      "name": "Dish name",
      "emoji": "one emoji that fits the dish",
      "search_term": "2 or 3 English words to find a photo of this dish",
      "time_minutes": 20,
      "difficulty": "easy",
      "servings": 2,
      "calories": 450,
      "protein_g": 28,
      "carbs_g": 40,
      "fat_g": 18,
      "ingredients": [
        {"name": "Eggs", "amount": 3, "unit": "pcs"},
        {"name": "Flour", "amount": 150, "unit": "g"}
      ],
      "steps": [
        {"text": "Whisk 3 eggs with 150 g flour in a bowl.", "timer_minutes": 0},
        {"text": "Fry the batter for 4 minutes on medium heat.", "timer_minutes": 4}
      ],
      "plating_tip": "One short tip"
    }
  ]
}
Rules:
- Suggest exactly 3 dishes that can be made mostly from the visible ingredients.
- calories, protein_g, carbs_g and fat_g are estimates PER SERVING, as whole numbers.
- Every ingredient has an exact amount. The unit must be one of: g, ml, pcs, tbsp, tsp. Use pcs for whole items such as eggs or onions.
- Every step must name the exact ingredients with their exact amounts, for example: Add 200 g pasta to the boiling water.
- timer_minutes is the waiting or cooking time of that step in whole minutes, or 0 if the step has no waiting time.
- The difficulty must be exactly one of: easy, medium, hard.
- If the photo does not show food, return an empty ingredients list and an empty dishes list.'''

hits = defaultdict(deque)
daily = {'day': '', 'count': 0}
exhausted = {}  # model name -> the day it ran out of free requests


def today():
    return time.strftime('%Y-%m-%d')


def visitor_is_over_limit(ip):
    now = time.time()
    recent = hits[ip]
    while recent and now - recent[0] > 3600:
        recent.popleft()
    if len(recent) >= MAX_PER_HOUR:
        return True
    recent.append(now)
    return False


def app_is_over_daily_limit():
    if daily['day'] != today():
        daily['day'] = today()
        daily['count'] = 0
    if daily['count'] >= DAILY_LIMIT:
        return True
    daily['count'] += 1
    return False


def is_busy(text):
    return '503' in text or 'UNAVAILABLE' in text or 'high demand' in text


def is_out_of_requests(text):
    return '429' in text or 'RESOURCE_EXHAUSTED' in text or 'quota' in text.lower()


def is_wrong_model(text):
    return '404' in text or 'NOT_FOUND' in text or 'not found' in text.lower()


def ask_ai(image_bytes, mime, prompt):
    # Tries each model in order. Busy: wait and retry once. Out of requests: skip it for today.
    last_error = None
    for model in MODELS:
        if exhausted.get(model) == today():
            continue
        for attempt in range(2):
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime), prompt],
                    config=types.GenerateContentConfig(response_mime_type='application/json'),
                )
                data = json.loads(response.text)
                print('Answered by', model, flush=True)
                return data
            except json.JSONDecodeError as error:
                last_error = error
                break  # strange answer: try the next model
            except Exception as error:
                last_error = error
                text = str(error)
                print('Model', model, 'failed:', text[:160], flush=True)
                if is_out_of_requests(text):
                    exhausted[model] = today()
                    break
                if is_wrong_model(text):
                    exhausted[model] = today()  # wrong name: skip it until tomorrow
                    break
                if is_busy(text) and attempt == 0:
                    time.sleep(2)
                    continue
                break
    raise last_error or RuntimeError('No model is available right now.')


@app.get('/')
def home():
    return send_from_directory('.', 'index.html')


@app.get('/manifest.webmanifest')
def app_manifest():
    response = send_from_directory('.', 'manifest.webmanifest', mimetype='application/manifest+json')
    response.headers['Cache-Control'] = 'no-cache'
    return response


@app.get('/service-worker.js')
def app_service_worker():
    response = send_from_directory('.', 'service-worker.js', mimetype='application/javascript')
    # Service worker updates should be checked instead of being pinned by an intermediary cache.
    response.headers['Cache-Control'] = 'no-cache'
    response.headers['Service-Worker-Allowed'] = '/'
    return response


@app.get('/icons/<path:filename>')
def app_icon(filename):
    allowed_icons = {
        'icon-192.png',
        'icon-512.png',
        'icon-512-maskable.png',
        'apple-touch-icon.png',
    }
    if filename not in allowed_icons:
        return jsonify({'error': 'Icon not found.'}), 404
    icon_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'icons')
    return send_from_directory(icon_dir, filename, max_age=86400)


@app.get('/health')
def health():
    return 'ok'


@app.errorhandler(413)
def too_big(error):
    return jsonify({'error': 'That photo is too large. Try a smaller one.'}), 413


@app.post('/analyze')
def analyze():
    photo = request.files.get('photo')
    if photo is None:
        return jsonify({'error': 'No photo received.'}), 400

    ip = (request.headers.get('X-Forwarded-For') or request.remote_addr or 'unknown').split(',')[0].strip()
    if visitor_is_over_limit(ip):
        return jsonify({'error': 'Too many photos in a short time. Please try again in a while.'}), 429
    if app_is_over_daily_limit():
        return jsonify({'error': 'The free daily limit of the app is used up. Please come back tomorrow.'}), 429

    lang = request.form.get('lang', 'en')
    if not re.fullmatch(r'[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?', lang):
        lang = 'en'

    image_bytes = photo.read()
    mime = photo.mimetype if photo.mimetype in ALLOWED_TYPES else 'image/jpeg'

    prompt = (
        PROMPT
        + '\nWrite every text value (ingredient names, dish names, steps and the plating tip) '
        + 'in the language with this code: ' + lang + '. '
        + 'Keep the JSON keys, the units, the difficulty word and the search_term in English.'
    )

    try:
        return jsonify(ask_ai(image_bytes, mime, prompt))
    except json.JSONDecodeError:
        return jsonify({'error': 'The AI answered in a strange format. Try again.'}), 502
    except Exception as error:
        return jsonify({'error': 'AI service error: ' + str(error)[:200]}), 502


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
