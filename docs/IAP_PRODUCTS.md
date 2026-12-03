# In-app products on Google Play and the App Store

`sync-iap-products.yml` creates and updates a game's real-money products from one CSV in the project. The CSV is the only source; prices and texts are not edited on the stores.

| Part | File |
|---|---|
| Reusable workflow | `.github/workflows/sync-iap-products.yml` |
| Logic | `scripts/iap/sync_iap_products.py` (Python standard library + `openssl`) |
| Caller to copy | `templates/consumer-40-sync-iap-products.yml` |
| Tests | `tests/test_sync_iap_products.py` (offline, fake stores) |

**Status:** tested offline against fake stores that follow the published API schemas. No run against a real store yet. Start with `check`.

## Set it up

1. Copy the template to `.github/workflows/40-sync-iap-products.yml` and set `csv-path`. GitHub only offers it after it is on the default branch.
2. Secrets (the same names as the release workflows):

   | Secret | For |
   |---|---|
   | `GOOGLE_PLAY_SERVICE_ACCOUNT_JSON` | Google Play. The account may view financial data and manage store presence |
   | `APP_STORE_CONNECT_KEY_ID`, `APP_STORE_CONNECT_PRIVATE_KEY` | App Store. The key's role is App Manager or Admin |
   | `APP_STORE_CONNECT_ISSUER_ID` | Team keys only. Leave it unset for an individual key |

3. The app must exist on both stores. Google Play needs a payments profile and one uploaded build with the billing library. The App Store needs the Paid Apps agreement.
4. Give the `production` environment required reviewers: `apply` runs in it, so each write then waits for an approval. Without reviewers, whoever may start the workflow may write to the stores.

## The CSV

One row per product. Other columns are ignored, and a row without an `Id` is skipped, so the game can keep its rewards in the same file.

| Column | Rule |
|---|---|
| `Id` | a-z, 0-9 and `_`. The store ID is `<app-id>.<Id>`, at most 100 characters. Never reuse one that a store already had |
| `Type` | `Consumable` (the only type that is synced) |
| `PriceUsd` | USA price, above 0, at most 2 decimals. The App Store only has fixed price steps; a wrong one is reported with the nearest |
| `Name` | en-US name, 2 to 30 characters |
| `Description` | en-US text, 1 to 45 characters |
| `Active` | `TRUE` = on sale, `FALSE` = not on sale |

Any mistake stops the run before a store is contacted.

When the CSV is in a folder per data version, write `{version}` in `csv-path`. It is replaced by the `version` input, or by the `version-key` line (default `currentBlueprintVersion`) of `version-file`.

## Inputs

| Input | Default | Meaning |
|---|---|---|
| `csv-path` | required | The product CSV |
| `app-id` | required | Android package name and iOS bundle ID |
| `mode` | `check` | `check` compares, `apply` writes and then reads the stores again |
| `store` | `both` | `both`, `google`, `apple` |
| `version`, `version-file`, `version-key` | | See above |
| `apply-environment` | `production` | GitHub Environment of an `apply` run |
| `toolkit-repo`, `toolkit-ref` | `Sparkore/unity-build-workflows`, `v7` | Where the script comes from. Keep the ref equal to the one in `uses:` |

## What a sync does

- It never deletes a product. One that is not in the CSV is only reported.
- A price is its own line in the report, in bold.
- Google Play: every other country gets the store's conversion of the USA price. A new price replaces the prices of all countries. Countries taken off sale by hand stay off.
- App Store: the USA is the base; Apple derives the other countries. A new price is refused when prices were set by hand for other countries or a later date.
- Texts in other languages stay as they are. A text change of an approved App Store product goes into a new version, which Apple reviews.
- `FALSE` takes a product off sale in every country. On the App Store, `TRUE` puts it back on sale in every country.
- The run fails when a store could not be read, a product was refused, or a difference is left after writing.

Not covered: subscriptions, non-consumables, review screenshots (an App Store product stays at `MISSING_METADATA` until one is added by hand) and sending products to review.

## The result

The run summary has a table per store. The artifact `iap-products` has the same as `iap-products.json`, for tools that start the workflow themselves:

```json
{
  "mode": "check", "appId": "com.company.game", "csv": "...", "problems": [],
  "stores": {
    "Google Play": {
      "status": "changes",
      "changes": [{"product": "pack_01", "field": "price", "old": "$3.99", "new": "$4.99", "applied": false, "error": ""}],
      "notes": []
    }
  }
}
```

`status` is `same`, `changes`, `applied` or `error` (then `error` may have the reason). `field` is `product`, `text`, `price` or `sale`. To find a run it started, a tool passes its own `request-id`; the template puts it in the run's name.

## Run it locally

```bash
export GOOGLE_PLAY_SERVICE_ACCOUNT_JSON="$(cat key.json)"
python3 scripts/iap/sync_iap_products.py --store google --app-id com.company.game --csv path/to/IapProduct.csv
```
