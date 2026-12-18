# Fridge Chef — Smart Kitchen update

This update adds a device-local cookbook and shopping list to the existing Fridge Chef project.

## What changed

- Added a Smart Kitchen entry point to the home screen.
- Added a Smart Kitchen screen with My Cookbook and Shopping List tabs.
- Added Save to cookbook and Add ingredients to shopping list actions after a recipe is completed.
- Saved recipes include the recipe data available from the AI response (steps, ingredients, nutrition, times, difficulty and plating tip).
- Shopping-list entries include ingredient quantities and source recipe; entries can be checked off, removed, or cleared when checked.
- Added a manual shopping-list item field.
- Updated the mobile tab highlight mapping and bumped the service-worker cache version.

## Storage and sync

The cookbook and shopping list use browser `localStorage`. They persist on the same browser/device, but are not synced to Supabase, other devices, or friends. Clearing browser site data can delete them. A future account-synced version should use Supabase tables with per-user row-level security.

## Deploy

1. Download and extract the ZIP.
2. Replace the matching files in the existing GitHub repository. Keep the `icons` folder.
3. Commit the changes.
4. Confirm the Render deployment finishes successfully.
5. Reopen the site and refresh it. On an installed PWA, close and reopen the app if it still shows the previous version.

No new Python package, environment variable, API key, or Supabase SQL migration is required for this update.

## Test checklist

1. Analyze a photo and open a recipe.
2. Finish the recipe and select **Save to cookbook**.
3. Return to the home screen and open **Smart Kitchen**; confirm the recipe appears in **My Cookbook**.
4. Open the recipe and use **Cook again**.
5. Finish a newly generated recipe with ingredient amounts, then choose **Add ingredients to shopping list**.
6. Open **Shopping List**, check off an item, add a manual item, remove an item, and choose **Clear checked**.
7. Reload the page and confirm both lists remain.
