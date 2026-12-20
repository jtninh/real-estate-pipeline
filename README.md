# Real estate data pipeline

This Python command-line tool collects and standardizes property records from PropertyRadar for export to CSV or [Google Sheets](https://github.com/jtninh/real-estate-pipeline#google-sheets). Use it to research a single property, export a saved list, or update a spreadsheet. **Syncs run only when you start them.** Run the command again whenever you want to refresh the data.

| Command | Purpose |
| --- | --- |
| `./pipeline radar lists` | Find saved lists in PropertyRadar |
| `./pipeline gis 19717024` | Look up a Los Altos APN without credentials |
| `./pipeline gis --all --dry-run` | Check existing spreadsheet rows against city GIS |
| `./pipeline sheets upload properties.csv --dry-run` | Check a saved export against Google Sheets |

## Contents

- [How it works](#how-it-works) and [prerequisites](#prerequisites)
- [Setup for macOS and Windows](#set-up-once)
- [Preview and export a saved list](#test-your-saved-list)
- [Google Sheets](#google-sheets)
- [GIS enrichment](#gis-enrichment)
- [Command reference](#command-reference) and [custom searches](#custom-searches-and-pagination)
- [Troubleshooting](#troubleshooting) and [operational safeguards](#operational-safeguards)
- [Development](#scripts-and-development)

## How it works

1. **Select records.** Choose a property, saved list, or search. Preview a sample to check that the results match what you need.
2. **Prepare the data.** The pipeline validates records and standardizes fields for export. For example, it removes dashes from assessor’s parcel numbers (APNs) while preserving leading zeros.
3. **Choose a destination.** Write a CSV, send rows directly to Google Sheets, or do both. A repeat sync matches records by ID, updates existing rows, and appends new ones. You can also sync a saved CSV without contacting the provider again.
4. **Enrich existing records.** Use the GIS command to look up zoning and historic resource information without fetching the property again.

## Getting started with PropertyRadar

PropertyRadar supplies the initial property records. Los Altos GIS supplies local planning data. The CLI uses each property’s `RadarID` to match rows in Google Sheets.

### Prerequisites

- **Project files** — Install Git and make sure you have access to the repository if you plan to clone it. If you already have a copy, skip the clone steps and open the project folder.
- **PropertyRadar** — To fetch records, you need an account with API access and an API token. For the walkthrough, have a saved list ready. You can also [try the sample search](#custom-searches-and-pagination).
- **Google Sheets (optional)** — To upload records, use a Google account with permission to create a spreadsheet or edit the destination. You can also use an approved service account with access to the spreadsheet. CSV exports work without Google access.

Start with [setup](#set-up-once), then [preview up to five properties from a saved list](#test-your-saved-list) for free.

Only `radar export --details` and `radar sheets --details` request full property details and can spend export credits or account balance. The interactive prompt checks the current allowance when available.

## Set up once

The project uses [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.11 or newer. Run commands from the folder containing `pipeline.py` and `uv.lock`. On first use, uv can download Python and the locked dependencies. No virtual environment activation is required.

On Windows, use [WSL for the full workflow](#windows-with-wsl) or [native PowerShell for previews and CSV exports](#windows-with-powershell).

### macOS

Install uv with `brew install uv` if needed. For a fresh copy, open Terminal and run

```sh
git clone https://github.com/jtninh/real-estate-pipeline.git
cd real-estate-pipeline
```

From the project folder, verify the installation and validate the sample search.

```sh
uv --version
./pipeline radar validate search.json
```

Continue to [Configure your API token](#configure-your-api-token).

### Windows with WSL

**Use WSL on Windows to create spreadsheets, upload records, or write GIS results to Google Sheets.**

If you don't already have [Windows Subsystem for Linux](https://learn.microsoft.com/en-us/windows/wsl/install), open PowerShell as Administrator and run

```powershell
wsl --install -d Ubuntu
```

Restart if prompted. Open **Ubuntu** from the Start menu and finish creating your Linux user. Run the remaining commands in Ubuntu. Install uv inside Ubuntu even if you already installed it in Windows.

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv --version
```

For a fresh checkout, clone into your Linux home directory to preserve Unix permissions and line endings. If you already have a Linux checkout, open its folder instead.

```sh
cd ~
git clone https://github.com/jtninh/real-estate-pipeline.git
cd real-estate-pipeline
./pipeline radar validate search.json
```

Continue to [Configure your API token](#configure-your-api-token). All `./pipeline` examples below run in Ubuntu. Keep using the same Linux account for Google sign-in and syncs.

### Windows with PowerShell

Native PowerShell supports validation, list lookup, previews, CSV export, rebuilds and Sheets dry runs. **For Sheets writes, use [WSL](#windows-with-wsl).**

Install uv with WinGet, then reopen PowerShell.

```powershell
winget install --id=astral-sh.uv -e
```

For a fresh copy, run these commands in PowerShell.

```powershell
git clone https://github.com/jtninh/real-estate-pipeline.git
Set-Location real-estate-pipeline
```

From the project folder, define the `Invoke-Pipeline` shortcut once per PowerShell session.

```powershell
uv --version
function Invoke-Pipeline {
    uv run --quiet --locked --isolated --no-dev python pipeline.py @args
}
Invoke-Pipeline radar validate search.json
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Save your token as described [below](#configure-your-api-token). Keep the project and exported data in a private folder under your Windows user profile. Replace `./pipeline` with `Invoke-Pipeline` in the examples. PowerShell variable names start with `$` when you assign them. Substitute your own ListID and RadarID before running these commands.

```powershell
Invoke-Pipeline radar lists
$LIST_ID = "123456"
Invoke-Pipeline radar preview $LIST_ID
$RADAR_ID = "P1234567"
Invoke-Pipeline radar export $RADAR_ID --output preview.csv
Invoke-Pipeline sheets upload preview.csv --create "Pipeline Test" --dry-run
```

### Configure your API token

The validation command prints the sample search as JSON without contacting PropertyRadar. It works before you add a token.

On macOS or WSL, run `cp -n .env.example .env` and `chmod 600 .env`, then open `.env` in your editor. The PowerShell steps above open it in Notepad. Replace the example value below with your raw token, without a `Bearer` prefix.

```dotenv
PROPERTYRADAR_API_TOKEN=your_token_here
```

An exported shell variable with the same name takes precedence. Keep tokens and downloaded data private. The project's Git ignore rules cover `.env`, CSV files and `*.raw.jsonl` archives.

## Test your saved list

### 1. Find the list ID

```sh
./pipeline radar lists
```

Find your `ListName` in the JSON `results` array. Use `GroupName` to distinguish similar names. Copy the numeric `ListID`. A `RadarID` identifies an individual property.

### 2. Preview properties by ID

Set `LIST_ID` to the numeric ListID from step 1. Keep this terminal open for the remaining examples.

```sh
LIST_ID=123456
./pipeline radar preview "$LIST_ID"
```

Look in `results` for up to five properties. Each row includes the RadarID and available fields such as city, state, county, property type (PType), beds, baths, square footage, estimated value (AVM), listing information and equity band. Missing fields are omitted. Street addresses require a paid export.

The CLI requests matching IDs, then makes one [free property lookup](https://developers.propertyradar.com/api/properties/get/properties/radarid) per ID with Purchase=0. The API determines page order. The preview may differ from your sorting in the app.

### 3. Check counts and credits

```sh
./pipeline radar summary "$LIST_ID"
```

Compare `totalResultCount` with My Lists. A summary can show `resultCount` of zero because it returns no individual records. Check `quantityFreeRemaining` when available. A zero summary cost does not guarantee a free detail export.

### 4. Export one property by default

Copy a property's `RadarID` from preview. Set `RADAR_ID` to that ID. The first command writes the free property preview to CSV. The second asks for confirmation before requesting one detailed record.

```sh
RADAR_ID=P1234567
./pipeline radar export "$RADAR_ID" --output preview.csv
./pipeline radar export "$RADAR_ID" --details --output property.csv
```

### 5. Export an entire saved list

Check that `LIST_ID` identifies the intended list. A numeric ListID without `--all` is rejected. The first command is free. **The second can spend one export per property across the entire list.**

```sh
./pipeline radar export "$LIST_ID" --all --output list-previews.csv
./pipeline radar export "$LIST_ID" --all --details --output properties.csv
```

The CLI gathers IDs in free pages of up to 100. It stops if the count changes or IDs repeat during paging. Detailed requests use those IDs in batches of up to 100. If a later batch fails, check the partial CSV and account usage before retrying. Running the full command again can charge for previously exported rows.

For `--details`, review the estimated remaining credits and type `y` or `yes` to proceed. Press Enter to cancel. Charges may apply beyond included credits. Purchases are non-refundable. For authorized automation, `--details --auto` skips the credit check and confirmation, including for a full list.

Default exports use one free lookup per property, so large lists take longer. The CSV has the same fields as preview, with blank cells for unavailable values.

```csv
RadarID,City,State,County,PType,Beds,Baths,SqFt,AVM,isListedForSale,ListingPrice,DaysOnMarket,EquityBand,DistressBand
```

The JSON export summary reports `rows` written and `totalResultCount` across all matches. The default mode is `preview`. With `--details`, the mode is `purchase` and the CSV uses a separate set of columns.

### What a detailed export saves

[PropertyRadar bills by property returned](https://help.propertyradar.com/en/articles/8769730-what-is-a-pay-per-record-api-endpoint). Adding fields to the same property request does not use extra exports. Requesting a property again can use another export.

`--details` requests the All fieldset plus additional fieldsets and individual fields on the [property search endpoint](https://developers.propertyradar.com/api/properties/post/properties). It makes no separate paid enrichment calls. Available fields depend on the record and account.

For `--output property.csv`, the CLI creates two private files. Both paths must be new.

- `property.csv` contains one row per property. The 50 core columns come first. Additional fields returned in any batch follow in alphabetical order. Objects and arrays such as transactions are stored as JSON in a cell.
- `property.raw.jsonl` contains one complete JSON response per successful detailed request, saved before CSV conversion. It can include sensitive owner and financial data. Keep it private.

Rebuild a CSV offline without spending credits or needing a token:

```sh
./pipeline radar rebuild property.raw.jsonl --output rebuilt.csv
```

A partial CSV includes only batches that passed validation. The raw archive can also contain a rejected final response. Inspect it before using `rebuild`, which processes every archived response without checking the original request IDs. Rebuilding it makes no API calls and cannot recover unreturned fields or older CSV-only exports. Check account usage before retrying a failed paid request.

### Core CSV columns

The 50 core columns are listed below. The first three are `RadarID`, `APN` (assessor’s parcel number) and `FIPS` (county code). CSV and Sheets exports remove dashes from APNs and keep leading zeros. Raw JSONL retains the original APN. Import APN, FIPS and ZIP codes as text to preserve leading zeros. A blank cell means the response lacked a value. Keep detailed exports private because they can include owner mailing addresses.

| Group | Fields |
| --- | --- |
| Identifiers and location | RadarID, APN, FIPS, Address, City, State, ZipFive, County, Latitude, Longitude, Subdivision, Zoning |
| Property features | PType, AdvancedPropertyType, Beds, Baths, SqFt, LotSize, LotSizeAcres, YearBuilt, Units, Stories, Pool |
| Ownership | Owner, Owner2, OwnerAddress, OwnerCity, OwnerState, OwnerZipFive |
| Valuation and taxes | AVM, ValuePerSF, EstimatedRent, AssessedValue, AssessedYear, AnnualTaxes, LandValue, ImpValue |
| Equity and loans | AvailableEquity, EquityPercent, EquityBand, TotalLoanBalance, NumberLoans |
| Transfers, listings and distress | LastTransferValue, LastTransferType, isListedForSale, ListingPrice, DaysOnMarket, inForeclosure, inTaxDelinquency, DistressBand |

See the [PropertyRadar field definitions](https://developers.propertyradar.com/api/properties/post/properties). Run `./pipeline radar schema` to inspect the local model without spending credits.

## Google Sheets

Both free and paid `radar sheets` runs use memory by default. They save no local property files unless you specify `--output-file`. Use the same target as `radar export` (a RadarID, a JSON search page or a numeric ListID with `--all`). For an existing CSV, use `./pipeline sheets upload FILE.csv`.

**Both commands write to Google Sheets by default.** Use `--dry-run` to estimate inserts and updates without uploading, creating local files or spending export credits. For an existing destination this reads the tab. For a new spreadsheet it validates the input locally without creating anything.

Complete [Google sign-in](#sign-in-with-google) and configure a spreadsheet before running these examples. Use the `RADAR_ID` and `LIST_ID` variables from the steps above.

For a detailed dry run, the CLI uses free property IDs and a free summary. Estimated credits include existing rows because PropertyRadar can charge for repeat pulls. The column estimate covers the 50 core columns. Extra fields are only known after purchase. Even with `--auto`, a dry run never purchases records.

```sh
./pipeline radar sheets "$RADAR_ID"
./pipeline radar sheets "$LIST_ID" --all --details --dry-run
./pipeline radar sheets "$LIST_ID" --all
```

For paid data use `--details`. This requires confirmation unless you also supply `--auto`. If an upload fails, the CLI reports the error and exits with status 1. Retrying a paid pull can spend credits again.

```sh
./pipeline radar sheets "$RADAR_ID" --details
```

**Optional local copy.** Use `--output-file PATH.csv` to save a private CSV. With `--details`, this also saves a raw JSONL archive. Use the second command below only to retry from the saved CSV without another PropertyRadar request. Neither command uploads the archive.

```sh
./pipeline radar sheets "$RADAR_ID" --details --output-file property-backup.csv
./pipeline sheets upload property-backup.csv
```

Check an existing CSV against your configured sheet with `./pipeline sheets upload preview.csv --dry-run`.

### Sign in with Google

Use desktop OAuth when service account keys are disabled. Leave the organization policy in place.

1. [Enable the Sheets API](https://console.cloud.google.com/apis/library/sheets.googleapis.com) in your Google Cloud project.
2. Configure [Google Auth Platform branding](https://console.cloud.google.com/auth/branding) if prompted. Under Audience, use Internal for your own Workspace organization if available. For External in Testing, add your Google email under Test users.
3. Under [Clients](https://console.cloud.google.com/auth/clients), click **Create client**, choose **Desktop app**, then download the JSON. Keep this file outside the repository and private.
4. Run the following with the actual downloaded filename. Choose the Google account with Editor access to the destination spreadsheet.

```sh
./pipeline sheets login ~/Downloads/client_secret_EXAMPLE.json
```

In WSL, use the mounted Windows path if you downloaded the JSON in Windows. Replace the username and filename below. If Ubuntu has no default browser and you have `wslview` installed, prefix the command with `BROWSER=wslview` to open your Windows browser.

```sh
./pipeline sheets login "/mnt/c/Users/YOUR_USERNAME/Downloads/client_secret_EXAMPLE.json"
```

Login opens a local browser and requests the Google Sheets scope, which permits reading and editing your spreadsheets. It sends no CSV data. The CLI caches a refresh token in `~/.config/real-estate-pipeline/sheets-token.json` with owner-only permissions. Rerun login if authorization expires. See [Google's Python setup guide](https://developers.google.com/workspace/sheets/api/quickstart/python). If your organization also restricts OAuth clients, ask your administrator to approve the app.

5. To create an empty spreadsheet, leave `GOOGLE_SPREADSHEET_ID` empty in `.env` and run `./pipeline sheets create "Real Estate Pipeline"`. This saves the ID and prints the URL.

To create and populate a spreadsheet in one command instead, leave the ID empty and run the following once. Add `--dry-run` to validate the input without creating the spreadsheet.

```sh
./pipeline sheets upload preview.csv --create "Real Estate Pipeline"
```

The CLI creates a spreadsheet with the configured tab, saves its ID in `.env`, uploads the CSV and prints the URL. Use the regular sync command below for later uploads. If the upload fails after creation, retry without `--create`. If creation times out before an ID is saved, check Drive for the file before retrying.

Alternatively, to use an existing spreadsheet, set the destination in `.env`. The URL or spreadsheet ID works. The tab name selects the destination regardless of the URL's gid.

```dotenv
GOOGLE_SHEETS_AUTH=oauth
GOOGLE_SPREADSHEET_ID=https://docs.google.com/spreadsheets/d/REPLACE_ME/edit
GOOGLE_SHEET_TAB=Properties
```

OAuth ignores `GOOGLE_APPLICATION_CREDENTIALS`. If you already use an approved service account, set `GOOGLE_SHEETS_AUTH=service_account`, set `GOOGLE_APPLICATION_CREDENTIALS` to its JSON path and share the spreadsheet with the service account email as Editor. No browser login is required in that mode.

### Write or refresh a tab

```sh
./pipeline sheets upload preview.csv
```

The first run creates the named tab if missing. Use an empty tab or an existing pipeline tab with unique headers in row 1 and unique RadarIDs in column A. The command adds missing columns, updates matching rows, and appends new IDs. Blank CSV cells leave existing values alone. It preserves unrelated columns and rows absent from the CSV. Values are written as literal text, including APNs and ZIP codes. Avoid sorting or editing the tab during a sync.

Large uploads use multiple requests. If a write fails, check the tab and rerun the same CSV to match rows by RadarID. For HTTP 403 or 404, verify the API is enabled, the spreadsheet ID is correct, and the signed-in account has Editor access. The local validation does not check Google permissions.

### Repeat a five-property test

Run `cp -n list.json pipeline-test.local.json`. In the copy, replace the placeholder `0` in `InList` with your numeric ListID. Keep `limit` at 5 and `start` at 0. Git ignores this local file.

```sh
./pipeline radar sheets pipeline-test.local.json --tab "Pipeline Test" --dry-run
./pipeline radar sheets pipeline-test.local.json --tab "Pipeline Test"
./pipeline radar sheets pipeline-test.local.json --tab "Pipeline Test" --dry-run
```

Each call reads the current list, which may change between calls. The upload uses free previews and the dry runs use free IDs. The tab override applies only to that invocation. Without it, the configured destination is used. The first check reads the destination and reports what would change. After applying, expect zero inserts and one update per matching RadarID on the second check. Update counts include matches whose values are already identical. The command leaves other rows in place if the list changes.

## GIS enrichment

Use [Los Altos GIS](https://map.losaltosca.gov/arcgis/rest/services/Public/PublicGISLayers/MapServer/58) independently of PropertyRadar. A single lookup prints JSON and never opens Sheets. Pass an eight-digit Los Altos APN with or without dashes.

```sh
./pipeline gis 197-17-024
```

For an existing spreadsheet, start with the dry run. It reads the configured tab, queries public GIS, and reports proposed changes and APNs needing review. Only the APNs and any parcel geometry needed for historic lookups go to the city. No PropertyRadar credentials or export credits are used.

```sh
./pipeline gis --all --dry-run
./pipeline gis --all
./pipeline gis --all --refresh --dry-run
./pipeline gis --all --refresh
```

- **Input** — Use a detailed tab with unique `RadarID` values in column A and headers `APN`, `FIPS` and `City`. Free previews lack parcel identifiers. Use `--tab "Other Tab"` to override the destination. Only rows with FIPS `06085`, city Los Altos and valid APNs are queried. Skipped rows stay unchanged.
- **Writes** — `--all` writes by default. It updates only the 12 GIS columns on existing rows, including blanking outdated GIS fields on refresh. Original zoning and notes stay intact. Reserve the names below for the pipeline. Avoid sorting or editing during a run.
- **Repeat runs** — Matched rows with the same APN, source and a recorded eligibility decision are skipped unless you add `--refresh`. Unresolved lookups and rows missing eligibility are retried. Counts describe the rows processed in this run. A failed GIS request stops the run before writing.
- **Stale results** — If a previously enriched row now has an invalid APN or unsupported location, the report lists its ID in `staleRadarIDs`. The old GIS cells remain unchanged. Check the inputs and rerun enrichment before relying on those results.
- **Review** — Missing, ambiguous or incomplete parcel matches have blank eligibility. Check `needsReview` and skipped counts in the JSON report. Confirm restrictions with the city before relying on these screening results.

| Columns | Meaning |
| --- | --- |
| `GISLookupAPN`, `GISSource`, `GISLookupStatus`, `GISLastUpdated` | Normalized APN, provider, match status and UTC lookup time |
| `GISZoning`, `GISIsR1` | City zoning and whether it starts with R1 |
| `GISHistoricResource`, `GISHistoricDesignation` | City historic flag and, for flagged parcels, the designation when available from [layer 59](https://map.losaltosca.gov/arcgis/rest/services/Public/PublicGISLayers/MapServer/59) |
| `GISZoningOverlay`, `GISSingleStoryOverlay` | Parcel overlay and whether it is R1-S |
| `GISCoastalZone` | False for matching Los Altos parcels based on Santa Clara County being outside the [California Coastal Commission’s mapped counties](https://coastal.ca.gov/maps/czb/). This is a geographic inference. |
| `GISEligible` | R1 prefix, no historic resource flag and outside the state Coastal Zone. R1-S is flagged separately and does not disqualify a property. |

## Command reference

The CLI automatically indents JSON responses and errors in a terminal. Piped or redirected JSON stays on one line for scripts.

| Command | Purpose | Token required |
| --- | --- | --- |
| `./pipeline --help` | Show all commands | No |
| `./pipeline radar export --help` | Show export arguments and flags | No |
| `./pipeline radar schema` | Print Pydantic JSON schemas for Search, Summary, Preview, Page and SavedLists | No |
| `./pipeline radar validate FILE` | Check a search file and print it with defaults | No |
| `./pipeline radar rebuild ARCHIVE --output PATH` | Recreate a CSV from a local raw archive | No |
| `./pipeline gis APN` | Look up a Los Altos parcel | No |
| `./pipeline gis --all [--refresh] [--dry-run]` | Enrich an existing tab | Google |
| `./pipeline sheets create "Title"` | Create an empty spreadsheet and save its ID | Google OAuth |
| `./pipeline sheets login CLIENT_JSON` | Authorize through Google in your browser | Desktop OAuth client |
| `./pipeline radar sheets TARGET` | Send a free preview from memory | PropertyRadar and Google |
| `./pipeline radar sheets TARGET --details` | Send paid details from memory | PropertyRadar and Google |
| `./pipeline radar sheets TARGET --output-file PATH.csv` | Export and upload via CSV | PropertyRadar and Google |
| `./pipeline sheets upload FILE.csv --create "Title"` | Create a spreadsheet, save its ID and sync | Google OAuth |
| `./pipeline sheets upload FILE.csv --tab "Pipeline Test" --dry-run` | Read the tab and plan changes without writing | Google OAuth or service account |
| `./pipeline sheets upload FILE.csv` | Sync by RadarID | Google OAuth or service account |
| `./pipeline radar lists` | Look up saved list names and IDs | Yes |
| `./pipeline radar preview SOURCE` | Show up to five property records for free | Yes |
| `./pipeline radar summary SOURCE` | Check matching counts and available cost metadata for free | Yes |
| `./pipeline radar export TARGET --output PATH` | Write free property preview fields to CSV | Yes |
| `./pipeline radar export TARGET --output PATH --details` | Confirm a detailed CSV export | Yes |
| `./pipeline radar export TARGET --output PATH --details --auto` | Export details immediately without confirmation | Yes |

For `TARGET` use a RadarID, a numeric ListID with `--all`, or a JSON file for a single page. Use a numeric ListID or JSON search file for `SOURCE`. Replace `FILE` with a search JSON path and `PATH` with a new CSV filename in an existing directory. Use `--help` after any subcommand for its syntax.

## Custom searches and pagination

For custom paging on a saved list, use the [local test copy](#repeat-a-five-property-test) to keep your ListID out of Git. Run `./pipeline radar validate pipeline-test.local.json`, then `./pipeline radar preview pipeline-test.local.json`. The preview respects `start` and caps `limit` at five.

[search.json](search.json) is a separate example for single-family properties in ZIP 97202. Edit it and run `./pipeline radar preview search.json` to try your own filters. Use the exact criterion names and value formats in the [PropertyRadar criteria reference](https://developers.propertyradar.com/criteria_reference). PropertyRadar checks field-specific rules.

A JSON file explicitly selects **one page**. Set `limit` to 1–100 records (default 5). Set `start` to the number of matches to skip (default 0). For the second page of five, change `start` to 5 and run:

```sh
./pipeline radar export pipeline-test.local.json --output list-previews-page-2.csv
```

Reset `start` to 0 to return to the first page. Only saved list exports with `--all` automatically page through results. Use `RadarID` to identify repeats when combining exports.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Missing token or HTTP 401 | Check the raw token in `.env` and any shell override. Run from the project root. |
| Validation error | Check the reported field, use a positive numeric ListID and verify the page size. |
| HTTP 400 | Check criterion spelling and value formats against the criteria reference. |
| HTTP 402 | Review available exports and balance in PropertyRadar before another purchase. |
| File already exists | Choose a new output path. The CLI refuses to overwrite files before sending the export request. |
| Timeout or write failure during purchase | Check account usage before retrying. A charge may have occurred and a disk error can leave a partial CSV. |

## Operational safeguards

This project is intended for property research and analysis. Users are responsible for obtaining their own API access and complying with each data provider’s terms. GIS results are informational. Verify them with the city before relying on them.

- Run one writer per spreadsheet. On macOS and Linux the CLI takes a local lock for Sheets writes, including paid pulls. It cannot coordinate with other computers or people editing the tab. Avoid sorting or editing during a sync.
- Before a detailed sync, the CLI resolves IDs for free and checks the existing tab against the core columns. It checks again with the returned fields before writing. A successful read does not guarantee write access. If the tab contains values in the proposed expansion area, the CLI stops to protect them.
- Treat the CSV, JSONL archive, Google credentials and spreadsheet as sensitive. The archive preserves unmodified API values. The CSV escapes formula-like text and doubles leading apostrophes, including in column headers. Sheets sync recognizes pipeline CSVs by their ordered preview or core column headers and removes one layer of escaping before writing literal text. Other CSV layouts are read literally.
- Files requested with `--output-file` remain on disk after upload. Keep them only as long as needed for recovery. A partial archive may lack later batches.

## Scripts and development

For data commands, parse the JSON object on stdout after exit code 0. Handled runtime errors return JSON on stderr with exit code 1. Invalid CLI syntax prints usage and exits with code 2. uv can also write setup messages to stderr. Keep `--details` out of unattended retries.

The tests use temporary credentials and block network connections. Run the tests and check the locked packages for published advisories:

```sh
uv run --locked --isolated python -m pytest -q
uv audit --locked
```

See PropertyRadar's [search and billing guide](https://help.propertyradar.com/en/articles/8769755-searching-using-the-api) and [saved lists API](https://developers.propertyradar.com/api/lists/get/lists).
