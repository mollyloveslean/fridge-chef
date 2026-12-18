# Fridge Chef — Personalized Cooking Update

## Added
- A Personal Cooking Profile panel on the home screen.
- Dietary styles: no restriction, vegetarian, vegan, and pescatarian.
- Ingredient exclusions: peanuts, tree nuts, dairy, eggs, wheat/gluten, soy, fish, shellfish, and sesame.
- Cooking goals: balanced meals, more protein, and more vegetables.
- Preferences are saved in the current browser using localStorage and sent with each `/analyze` request.
- Backend allowlists preference values and adds selected restrictions to the recipe-generation prompt.
- Recipe generation now asks for up to three dishes rather than forcing three when dietary constraints cannot be met.
- An in-app warning explains that AI suggestions cannot guarantee allergy safety.
- PWA cache name bumped to v2 so installed clients refresh the app shell.

## Important limits
- Preferences are device/browser-specific and are not synced to Supabase accounts.
- Selected preferences are sent to the AI provider as part of each recipe request; the app does not save them in its own database.
- The model may still miss hidden ingredients, derivatives, package-label information, or cross-contact. This feature is not an allergy-safety system. Always verify ingredients and labels independently.
- This update has been syntax-checked, but the Flask server could not be run in the build environment because Flask and google-genai are not installed here. Test the deployed app before relying on it.

## Deploy
1. Extract this ZIP.
2. Upload the contents of `fridge-chef-main` to the existing GitHub repository, keeping the `icons` folder.
3. Commit the changes.
4. Check Render until the deployment is Live.
5. Hard-refresh the website.
6. Open **Personalize recipes**, save preferences, then upload a new food photo to test the recipe flow.
