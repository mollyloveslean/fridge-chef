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
MODEL = os.environ.get('GEMINI_MODEL', 'gemini-4-hydrogen')

MAX_PER_HOUR = 12   # photos per visitor per hour
DAILY_LIMIT = 300   # photos for the whole app per day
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
      "steps": ["Step 1", "Step 2"],
      "plating_tip": "One short tip"
    }
  ]
}
Suggest exactly 3 dishes that can be made mostly from the visible ingredients.
The difficulty must be exactly one of: easy, medium, hard.
If the photo does not show food, return an empty ingredients list and an empty dishes list.'''

hits = defaultdict(deque)
daily = {'day': '', 'count': 0}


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
    today = time.strftime('%Y-%m-%d')
    if daily['day'] != today:
        daily['day'] = today
        daily['count'] = 0
    if daily['count'] >= DAILY_LIMIT:
        return True
    daily['count'] += 1
    return False


@app.get('/')
def home():
    return send_from_directory('.', 'index.html')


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
        + '\nWrite every text value (ingredients, dish names, steps and the plating tip) '
        + 'in the language with this code: ' + lang + '. '
        + 'Keep the JSON keys, the difficulty word and the search_term in English.'
    )

    try:
        response = client.models.generate_content(
            model=MODEL,
            contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime), prompt],
            config=types.GenerateContentConfig(response_mime_type='application/json'),
        )
        return jsonify(json.loads(response.text))
    except json.JSONDecodeError:
        return jsonify({'error': 'The AI answered in a strange format. Try again.'}), 502
    except Exception as error:
        return jsonify({'error': 'AI service error: ' + str(error)[:200]}), 502


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)