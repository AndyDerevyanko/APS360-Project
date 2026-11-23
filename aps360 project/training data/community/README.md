# Community build collection

This collection covers the nine websites requested on November 22, 2026. Original
public build files are preserved, with source URLs, attribution and SHA-256 hashes.
The collection does not run the Minecraft world pipeline or its tests.

Start with `collection_report.json` for per-site totals and access limits, or
`catalog.csv` for titles, authors, file paths and individual download results.
Each site's `files/` directory contains its native files. Completed sources also
have a `<source>-builds.zip` archive when packaging has been run.

MCBuild uses modern `.schem` downloads where available, with `.litematic` and
legacy `.schematic` fallbacks. `preferred_path` identifies the preferred file, also
listed first in each build's `files` array. Earlier legacy downloads are retained
as alternatives. The report counts any builds available only in legacy format.

`meta.jsonl` contains the portable build inventory. The local `records/` caches
retain additional source metadata. Files and caches are ignored by Git; scripts,
inventories and reports are tracked. Identical content from different sites keeps
its original attribution; `unique_file_hashes` reports content duplicates.

BuildGuides exposes block data as JSON. Its `block_ids.json` maps numeric material
IDs to Minecraft names, and `encoding.json` documents the array order and direction
transform. Original block states and block-entity SNBT are retained. Premium guides
are recorded without requesting their protected block data.

CAPTCHA, sign-in, purchase and bulk-download restrictions are recorded explicitly.
Catalog-only entries are not counted as downloaded builds. SeedLander's accessible
response was a verification page; CreateMod's API documentation prohibits bulk
schematic collection and requires an API key.

Run from the Minecraft-Tools project root:

```powershell
py -3.13 'aps360 project/data_collection/community_download.py' phantom schematicraft mcbuild
py -3.13 'aps360 project/data_collection/community_download.py' buildguides buildpaste mineschematic schemstudio
py -3.13 'aps360 project/data_collection/community_catalog.py'
py -3.13 'aps360 project/data_collection/community_retry.py' --after-main
py -3.13 'aps360 project/data_collection/community_report.py' --package
```

Each source resumes from its local records. Completed downloads are reused;
transient failures are retried on the next run. MCBuild's download-page countdown
and session cookies are retained. Rate-limit responses pause the source and slow
subsequent requests. The report lists missing or unavailable originals instead of
replacing them with screenshots or previews.
