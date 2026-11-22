# Shulkr build archive

Public builds collected from <https://www.shulkr.com/en> on November 22, 2026.
Discovery uses the site's English schematic URLs in its published sitemap. All
available file variants are included, rather than just each build's primary file.

The snapshot contains **778 builds and 927 file variants**, with 92,128,424 bytes
of native build data. Every native file matches its recorded SHA-256 hash, and
every build retains its author metadata.

- `schematics/`: standard Minecraft files, `.schem` for Java and `.mcstructure`
  for Bedrock. Names are `<build-id>__<file-id>.<format>`.
- `shulkr-schematics.zip`: a portable copy of the standard files and inventories.
- `builds/`: the corresponding native `.shulkr` files, without conversion.
- `catalog.csv`: one row per variant, including title, author, category, dimensions,
  block count, source page and paths to both files. Open this to browse the archive.
- `meta.jsonl`: build descriptions, attribution, category/style/tags, file metadata,
  download sizes and SHA-256 hashes.
- `metadata/`: complete public API responses, one JSON file per build.
- `index.csv`: the discovered build URLs.
- `exports.jsonl`: export results, SHA-256 hashes and validation results.
- `summary.json` and `export_summary.json`: final counts and any failures.
- `runtime/`: cached public converter modules and their hashes.

The binary files, individual cache records, runtime assets and logs are local
dataset artifacts ignored by Git. The inventory and collection scripts are tracked.
Author names and source URLs are retained; the archive does not assign a new license
to the community builds.

To resume or collect again from the project root:

```powershell
py -3.13 'aps360 project/data_collection/shulkr_download.py'
py -3.13 'aps360 project/data_collection/shulkr_export.py'
py -3.13 'aps360 project/data_collection/shulkr_package.py'
```

The exporter requires Node.js 22 or later. It uses Shulkr's own public converter,
keeps the native files, checks downloaded SHA-256 hashes on resume, verifies native
dimensions and block counts against the catalog, and reads each exported NBT file
to verify its dimensions. Each conversion runs in its own process so a bad or very
large build can be recorded as a failure without stopping the remaining exports.
`--follow` allows exporting while the downloader is running. Download requests are
rate limited and retry transient errors. No Minecraft world pipeline steps or tests
are involved.
