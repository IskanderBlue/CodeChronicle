# Permit history finds the AS-OF date

**Prefix:** `b-` — medium priority, actionable now. The card ends in a code
change, so it is code. Do step 0 first. Step 0 is a conversation, and step 0
can stop the card.

## Why this card exists

A search needs a date. The reader usually does not know the date.

A reader knows an address: "the house on King St W", "the tenant fit-out at
54 Bridgeport Rd E". The code that applies to work on that building is usually
the code in force on the date of the permit application. The reader must find
that date in a filing cabinet, a municipal records request, or a telephone
call. CodeChronicle then answers in seconds, but the reader loses the time
before the search starts.

Five Ontario municipalities publish their permit records as open data. Three
of the five publish the application date. So CodeChronicle can do this:

1. The reader types an address.
2. CodeChronicle shows the permits for that address, with the dates.
3. The reader clicks a permit. The AS-OF picker takes the date of that permit.
4. The search runs against the code in force on that date.

### Why this can bring money

- **A new reason to arrive.** "Which code applied to this building?" is the
  question that a reader has. A permit lookup answers the first half of that
  question, and the search answers the second half.
- **The date often points at a paid edition.** The free tier is OBC 2006 only
  (`accounts/access.py`). A permit from 1998, 2015, or 2025 sends the reader to
  OBC 1997, 2012, or 2024. The lookup shows the reader that the answer exists,
  and the reader needs Pro to read the answer.
- **A reader asked for part of this.** A 3-star Capterra review of OpenGov
  Permitting, from a planner in February 2025: *"Lack of info on past permits
  on the location page. Makes it impossible to see what a past permit was
  for."*
- **The competitors sell something different.** PermitIndex, BuildData,
  TorontoPermits, and Builtie sell new permits as sales leads for contractors.
  Nobody that we found joins a past permit to the code edition in force.

## Step 0: confirm the need before the build

Add one question to `tasks/ao-first-customer-conversations.md`:

> "When you need an old edition, how do you find the date?"

- If most answers are "the permit", continue.
- If most answers are "the client tells me" or "the drawings", move this card
  to `maybe/`. Write the answers into the card, so nobody argues the idea
  again from the start.

## Where to get the permits

All sources are free. Each source has a public API with no key. I checked each
source on 12 September 2026 and got real records.

| Municipality | Records | Access | Update | Application date | Notes |
|---|---|---|---|---|---|
| Toronto | 205,984 active; cleared permits in separate files for each year from 2000 | CKAN `datastore_search`, dataset `building-permits-active-permits` | Daily | Yes (`APPLICATION_DATE`) | Also `CURRENT_USE`, `PROPOSED_USE`, occupancy percentages (`ASSEMBLY`, `RESIDENTIAL`, ...) |
| Kitchener | 76,093 | ArcGIS `services1.arcgis.com/qAo1OsXi67t7XgmS/.../Building_Permits/FeatureServer/0` | Daily | Yes | Also `ROLL_NO`, `STOREYS_PROPOSED`, `TOTAL_GFA_M2`, `SPECIAL_CONDITIONS` |
| Mississauga | 34,615 (from 2018) | ArcGIS `services6.arcgis.com/hM5ymMLbxIyWTjn2/.../Issued_Building_Permits/FeatureServer/0` | Not stated | Yes | Also `SCOPE`, `BLDG_TYPE`, `STOREYS` |
| Waterloo | 33,387 | ArcGIS `services.arcgis.com/ZpeBVw5o1kjit7LT/.../City_of_Waterloo_Building_Permits/FeatureServer/0` | Daily | **No**, issue date only | `SUBDESC` names the OBC occupancy group, for example "Group D" |
| Cambridge | 14,000 | ArcGIS `services5.arcgis.com/LTaPSxJTf948f8sm/.../Building%20Permits/FeatureServer/0` | Not stated | **No**, issue date only | Small field set |
| Ottawa | Over 200,000 | Monthly Excel files on open.ottawa.ca | Monthly | Not checked | No live API. The first version does not include Ottawa. |

Toronto API base: `https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action/`.

### The fields in each source

The names are the names that each API returned.

- **Toronto:** `PERMIT_NUM`, `REVISION_NUM`, `PERMIT_TYPE`, `STRUCTURE_TYPE`,
  `WORK`, `STREET_NUM`, `STREET_NAME`, `STREET_TYPE`, `STREET_DIRECTION`,
  `POSTAL` (first 3 characters only), `GEO_ID`, `WARD_GRID`,
  `APPLICATION_DATE`, `ISSUED_DATE`, `COMPLETED_DATE`, `STATUS`,
  `DESCRIPTION`, `CURRENT_USE`, `PROPOSED_USE`, `DWELLING_UNITS_CREATED`,
  `DWELLING_UNITS_LOST`, `EST_CONST_COST`, `ASSEMBLY`, `INSTITUTIONAL`,
  `RESIDENTIAL`, `BUSINESS_AND_PERSONAL_SERVICES`, `MERCANTILE`, `INDUSTRIAL`,
  `INTERIOR_ALTERATIONS`, `DEMOLITION`, `BUILDER_NAME`.
- **Kitchener:** `PARCELID`, `PERMITNO`, `FOLDERRSN`, `PERMIT_TYPE`,
  `PERMIT_TYPE_CODE`, `ROLL_NO`, `FOLDERNAME` (the address, sometimes with a
  business name), `LEGAL_DESCRIPTION`, `PERMIT_STATUS`, `STATUS_CODE`,
  `APPLICATION_DATE`, `ISSUE_DATE`, `FINAL_DATE`, `EXPIRY_DATE`, `ISSUE_YEAR`,
  `ISSUED_BY`, `SUB_WORK_TYPE`, `WORK_TYPE`, `WORK_CODE`,
  `PERMIT_DESCRIPTION`, `CONSTRUCTION_VALUE`, `TOTAL_UNITS`, `UNITS_CREATED`,
  `UNITS_LOST`, `UNITS_NET_CHANGE`, `REAR_YARD_RQRD`, `LEFT_SIDE_YARD_RQRD`,
  `RIGHT_SIDE_YARD_RQRD`, `SPECIAL_CONDITIONS`, `OWNERS`, `APPLICANT`,
  `CONTRACTOR`, `CONTRACTOR_CONTACT`, `EXTRACTION_DATE`, `PERMIT_FEE`,
  `STATCANGROSSAREA_M2`, `EXISTING_GFA_M2`, `PROPOSED_GFA`, `TOTAL_GFA_M2`,
  `OCCUPANCY_PERMITTED_DT`, `ROWHOUSE_UNITS_CREATED`, `STOREYS_PROPOSED`,
  `GFA_GROUPC_CONSTR_SQFT`, `NEW_FLOOR_AREA_SQFT`.
- **Mississauga:** `BP_NO`, `STATUS`, `ADDRESS`, `UNIT_NO`, `DESCRIPTION`,
  `SCOPE`, `FILE_TYPE`, `BLDG_TYPE`, `APP_DETAIL`, `APPL_AREA`, `STOREYS`,
  `EST_CON_VALUE`, `RES_UNITS`, `DEMO`, `POSTAL_CODE`, `BLDG_NO`, `WARD`,
  `ZAREA`, `LATITUDE`, `LONGITUDE`, `APPLICATION_DATE`, `ISSUE_DATE`,
  `COMPLETE_DATE`.
- **Waterloo:** `PERMIT_ID`, `PERMIT_NUM`, `ADDRESS_ID`, `ADDRESS`,
  `ISSUE_YEAR`, `STATUS`, `PERMITTYPE`, `PERMITDESC`, `SUBCODE`, `SUBDESC`,
  `WORKCODE`, `WORKDESC`, `DESCRIPTN`, `ISSUEDATE`, `LOCATION` (the legal
  description), `CONTRVALUE`, `UNITS`, `BEDROOMS`, `PROPAREA`, `LONGITUDE`,
  `LATITUDE`.
- **Cambridge:** `HOUSE_NUMBER`, `STREET_NAME`, `FOLDERPROPERTYUNIT`,
  `FOLDERYEAR`, `FOLDERSEQUENCE`, `FOLDERSECTION`, `FOLDERREVISION`,
  `FOLDERDESC`, `STATUSDESC`, `ISSUEDATE`, `FINALDATE`, `CONSVALUE`,
  `BI_ZONE`, `SUBDESC`, `WORKDESC`, `PROP_NEW_UNITS`, `NEW_SS_SUITE`.

The ArcGIS dates are milliseconds since 1970-01-01 UTC.

**Warning:** Read the licence of each municipality before the first load.
Each portal names an open government licence, but the Toronto API returned
"License not specified". Record the licence name, the licence URL, and the
attribution text for each source in `data/`.

## The rules

- **Store no personal names.** Toronto sends `BUILDER_NAME`. Kitchener sends
  `OWNERS`, `APPLICANT`, `CONTRACTOR`, and `CONTRACTOR_CONTACT`. The loader
  drops these fields before the rows reach the database. Add a test that fails
  if a model field has one of these names.
- **The permit gives the dates. The existing clause-based date handling
  decides the edition.** This card adds no rule for dates or transitions.
- **Every permit row states its source and its retrieval date**, the same as
  every export.
- **No page for each address in the first version.** A page for each address
  multiplies the crawl cost (see "Crawlers" in `CLAUDE.md`), and a page for
  each address puts a home's history in front of every search engine. The
  lookup is a form, and `robots.txt` refuses the lookup route.

## A proposed shape

The implementer can change this shape. The rules above do not change.

- **Model** in `core/models.py`: `Permit` — `source`, `permit_number`,
  `address_normalized`, `address_display`, `application_date` (null allowed),
  `issue_date`, `completed_date`, `work_description`, `permit_type`,
  `structure_type`, `retrieved_at`. Unique on (`source`, `permit_number`,
  revision).
- **Source list** in `data/permit_sources.py`: the URL, the field map, the
  licence, and the attribution for each municipality.
- **Loader**: `python manage.py load_permits --source toronto`. The loader
  replaces the rows for one source in one transaction.
- **Refresh**: one scheduled run each week is enough. A reader looks for old
  permits, not for yesterday's permit.
- **Package**: a new `permits/` package with
  `ALLOWED_IMPORTS = ("shared", "data", "core")`.
  `tests/structure/test_import_manifests.py` checks the manifest.
- **UI**: a "Find the date from a permit" link beside the AS-OF picker in
  `templates/search.html`. The link opens a dialog. The dialog fetches its
  panel, the same as `web:citation_panel`, so no form renders on a read page.
  A click on a permit sets the AS-OF picker and closes the dialog.
- **Address match**: normalize the street type and the direction ("ST",
  "Street", "E", "East"). Use `rapidfuzz`, which is already a dependency, for
  the near matches. Show the reader the address that matched.

## What to measure

Add two `EngagementEvent.EventType` values:

- `PERMIT_LOOKUP` — a reader searched an address. `context` holds the source
  and the result count, not the address.
- `PERMIT_DATE_USED` — a reader clicked a permit and the search ran with that
  date. `context` holds the edition that the date selected and whether the
  edition is gated.

Show both counts on `/insights/`. The number to watch: of the readers who used
a permit date that opened a gated edition, how many started a Pro checkout.

## Done when

- Step 0 is done, and the answers are in this card.
- The licence and the attribution for each source are in `data/permit_sources.py`.
- Toronto, Kitchener, Mississauga, Waterloo, and Cambridge load with
  `load_permits`.
- No personal name field exists in the model, and a test enforces that.
- A reader can type an address, click a permit, and get a search at that date.
- A permit with only an issue date (Waterloo, Cambridge) goes through the same
  date handling as a permit with an application date.
- `/insights/` shows `PERMIT_LOOKUP` and `PERMIT_DATE_USED`.
- A card in `tasks/` sets a date, 60 days after release, to read the counts.
  Use `tasks/x-exports-60-day-review.md` as the model.

## Out of scope for the first version

- Ottawa. The data is in monthly Excel files with no live API, and nobody has
  checked the fields yet. Add Ottawa in a separate card after somebody checks
  that the files have an application date and an address.
- A page for each address.
- Permit alerts or new-permit feeds. That market has many competitors.

## Related

- `tasks/ao-first-customer-conversations.md` — step 0 adds one question here.
- `tasks/x-exports-60-day-review.md` — the model for the review card.
- `accounts/access.py` — the tier gate that the permit date leads the reader
  to.
