# Fridge Chef

Fridge Chef is a Flask + HTML/CSS/JavaScript cooking app. The current source includes:

- Gemini-powered ingredient recognition and recipe suggestions.
- Step-by-step cooking mode, nutrition estimates, ingredient amounts and timers.
- Supabase-backed accounts, profiles, friends, dish posts, ratings and leaderboards.
- The Veggie Chop practice game and friend duels.
- A Progressive Web App (PWA) manifest, install icon set and app-shell service worker.

## Run locally (Windows)

1. Install Python 3.11 or newer.
2. Open Command Prompt in this folder.
3. Create and activate a virtual environment:

   ```bat
   python -m venv .venv
   .venv\Scripts\activate
   ```

4. Install dependencies:

   ```bat
   pip install -r requirements.txt
   ```

5. Set the Gemini API key in the same Command Prompt window. Do not paste the key into source files or commit it:

   ```bat
   set GEMINI_API_KEY=YOUR_KEY_HERE
   ```

6. Start the app:

   ```bat
   python server.py
   ```

7. Open `http://127.0.0.1:5000`.

The Supabase publishable key and project URL are configured in the frontend. The Supabase database tables, row-level security policies and SQL functions must also exist in the Supabase project; they are not created by running Flask.

## Deploy on Render

Use the repository root as the service root, install from `requirements.txt`, and use this start command:

```bash
gunicorn server:app --workers 1 --threads 4 --timeout 120
```

Add `GEMINI_API_KEY` in Render's Environment settings. Never upload `.env`, a Gemini key, a Supabase `service_role` key, or any other private credential to GitHub. The Supabase publishable key is intended for browser use; database security depends on correct RLS policies and restricted SQL function permissions.

## Install Fridge Chef

The app must be served over HTTPS for installation and service workers to work (Render's standard `onrender.com` address uses HTTPS).

- **Android / supported desktop browsers:** open the app and use the **Install app** button when the browser makes installation available.
- **iPhone / iPad:** open the site in Safari, tap Share, choose **Add to Home Screen**, then tap Add.

The service worker caches the app shell and icons so the home page can reopen offline. AI analysis, Supabase sign-in, friends, and other server-backed features still require an internet connection.

## PWA files

- `manifest.webmanifest` - app name, display mode, theme and icon declarations.
- `service-worker.js` - app-shell cache and offline fallback.
- `icons/` - 192 px, 512 px, maskable and Apple touch icons.

## Important production notes

- The current Gemini model IDs are a configurable fallback list in `server.py` (`GEMINI_MODELS` can override it). Confirm that every model ID is currently available to your Google AI Studio project before relying on the list.
- The current per-visitor and daily request counters are stored in process memory. They are suitable only as a lightweight development guard, not a reliable public quota system. A production launch should use a shared persistent rate limiter and server-side abuse controls.
- The app should be tested with the actual Supabase project before a public release. In particular, verify `find_profile`, `game_points`, `submit_duel_score`, the `duels` table and all RLS policies.
- AI nutrition values are estimates and should not be presented as medical or dietary advice.

## Personal cooking preferences

The home screen includes dietary style, ingredient exclusions and cooking goals. These settings are stored in the visitor's browser (localStorage) and sent with each photo analysis request. They are not synchronized between devices or accounts. Allergy preferences are only a recipe-filter prompt, not a guarantee of food safety; users must check product labels and cross-contact.
