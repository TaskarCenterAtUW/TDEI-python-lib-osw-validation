# Change log

### 0.6.0 - 2026-12-22
- Added [#4778](https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/4778): support for OSW schema 0.4, using the schema files from the upstream `0.4` release, plus `minItems: 1` on `features` (as in the bundled 0.3 schemas) so an empty file gets a clear error. Datasets declaring 0.2, 0.3 and 0.4 are all supported.
- The schema is now chosen per file from the version in its `$schema` URI. 0.2 and 0.3 datasets validate exactly as before (0.2 against the 0.3 schemas plus the 0.2 restriction check). A missing or unknown version is checked against 0.4, which reports the `$schema` problem.
- Datasets that mix 0.4 files with 0.2 or 0.3 files are rejected, with an error listing the version found in each file. Mixing 0.2 and 0.3 is still accepted, because both use the same schema. Files with a schema override are not compared.
- `schema_file_path`, `schema_paths` and `line_schema_path` overrides still take precedence, whatever version a file declares.
- `DEFAULT_DATASET_SCHEMAS`, and the default `dataset_schema_paths` on a validator, now point at the 0.4 files.
- Features that fail a 0.4 schema are reported with the specific problem (field, value and accepted values) for the feature type they most resemble, instead of a dump of the whole feature.

### 0.5.2 - 2026-11-26
- Fixed [#4737](https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/4737): dropped support for the deprecated `.OSW.geojson` filename convention. Only `<dataset>.geojson` and `*.<dataset>.geojson` are accepted now, so files such as `b.graph.nodes.OSW.geojson` and `b.graph.edges.OSW.geojson` are reported as unsupported `.geojson` files instead of being validated.
- Legacy names are also no longer used to pick a dataset schema, so a file named `nodes.OSW.geojson` is not validated against the nodes schema.
- Updated the unsupported-filename error message to list only the two supported forms, renamed the legacy-named test fixtures to the supported convention, and added coverage asserting legacy names are rejected.

### 0.5.1 - 2026-11-04
- Removed `mixed` from the allowed `leaf_type` values in the OSW 0.3 points schema. The accepted values are now `broadleaved`, `leafless`, and `needleleaved`.

### 0.5.0 - 2026-08-05
- Coordinates with more than `coordinate_precision` (default seven) decimal places are now validation errors instead of a warning. Each offending feature is reported individually with its filename and feature index, and validation stops before schema checks when any are found.
- Removed `ValidationResult.warnings` and the `COORDINATE_PRECISION_WARNING` constant; the precision message is now part of `errors`/`issues`.
- Changed `allow_zero_length_lines` to default to `True`. Set it to `False` to reject collapsed `LineString` geometries.
- Confirmed there is no `_u_id != _v_id` constraint in the validator or the schemas: an edge may start and end at the same node. A self-loop with real length always passes; one collapsed to a point is governed solely by `allow_zero_length_lines`, and is reported as a geometry problem rather than a reference problem.
- Made `issues[].filename` consistent across every error: it is now always the GeoJSON filename the problem was found in (`opensidewalks.edges.geojson`), never the internal dataset key (`edges`, `zones`) or the `All` placeholder. Error text that named a dataset key now names the file too, so `Duplicate _id's found in nodes` reads `Duplicate _id's found in nodes.geojson`.
- Coordinate precision errors now tell users how to fix the data: `Reduce them to at most 7 decimal places; you can use the OSW data wizard tool to clean this up.`
- Null/NaN errors in `ext:*` properties now point at the same remedy: `... provide a valid value or remove this property. You can use the OSW data wizard tool to clean this up.`
- Added coverage confirming coordinate precision is judged on written decimal places and never on how close a value is to a shorter one. Anything with 8 or more decimal places is rejected (`48.9999999999`, `49.0000000001`, `49.00000000`); anything with 7 or fewer is accepted (`49`, `49.0`, `49.0000000`). Exponent notation is measured after normalization.

### 0.4.5 - 2026-07-21
- Added immutable `ValidationConfig` support. Users can override the 2,000-vertex limit, seven-decimal coordinate warning threshold, and zero-length line handling per validator instance. Zero-length `LineString` geometries are rejected by default and can be allowed with `allow_zero_length_lines=True`.
- Fixed [#3982](https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/3982): edge `_u_id`/`_v_id` endpoints and zone `_w_id` vertices must now exactly match their referenced node coordinates; the previous `1e-7` tolerance was removed.
- Added [#4047](https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/4047): input coordinates with more than seven decimal places produce a non-blocking message through `ValidationResult.warnings` without changing validation errors or validity.
- Added [#4048](https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/4048): edge, line, polygon, and zone geometries containing more than 2,000 vertices are rejected, including supported external line and polygon geometries.
- Added feature-level errors for line and polygon geometries whose coordinates all collapse to one location, including the feature ID, dataset, and feature index, while suppressing duplicate generic invalid-geometry messages.
- Added boundary, regression, and real-data coverage for exact coordinate matching, coordinate precision warnings, geometry vertex limits, and collapsed-geometry reporting.

### 0.4.4 - 2026-07-01
- Fixed dataset filename classification so names containing dataset tokens in the prefix, such as `River._edges_.nodes.geojson`, are classified by their final dataset suffix instead of by loose substring matching.
- Supported filename detection now consistently accepts only these four forms for each dataset type: `<dataset>.geojson`, `*.<dataset>.geojson`, `<dataset>.OSW.geojson`, and `*.<dataset>.OSW.geojson`.
- Rejected ambiguous glued or marker-style names such as `roadnodes.geojson`, `roadedges.geojson`, and `River._edges_.geojson` with clearer unsupported-file guidance.
- Added regression coverage using `tests/assets/3750.zip` plus unit tests for accepted and rejected filename formats across dataset keys.
- Updated the README supported-filenames section to document the accepted formats and invalid examples.

### 0.4.3 - 2026-06-03
- Removed the `maximum: 5000` constraint from `length` in the OSW 0.3 edges and lines schemas so longer paths, including `length: 6629.35`, validate successfully.
- Added regression coverage for long `length` values using `tests/assets/max-length-error.zip`, plus boundary tests for `length: 0` and `length: -1`.

### 0.4.2 - 2026-05-30
- Changed the upfront null/NaN precheck to reject only actual JSON null values and numeric NaN values in `ext:*` extension properties; schema-owned properties are left to schema validation, and string values such as `"null"` and `"nan"` are no longer rejected by this precheck.

### 0.4.1 - 2026-05-28
- Fixed misleading `Expecting value: line 1 column 1 (char 0)` failure when loading GeoJSON files containing `ext:*` extension properties with mixed value types across features (e.g. `ext:TextRotation` numeric in some features and string in others). Extension properties are now stripped before the internal GeoPandas load used for geometry and `_id` integrity checks; schema-level validation of `ext:*` properties is unchanged.
- Added regression coverage for the mixed-type `ext:*` load path in `tests/unit_tests/test_helpers.py` and added `tests/assets/SDOT_lanewidth_osw.points.geojson.zip` as the reproducer dataset.
- Excluded `version.py` from the coverage report via a new `.coveragerc`.

### 0.4.0 - 2026-04-30
- Added geometry mapping consistency validation: `_u_id` and `_v_id` references in edges are now verified against the actual start/end coordinates of the referenced node geometries.
- Added `_w_id` coordinate mapping validation for zones: each referenced node coordinate must be a vertex of the zone's polygon exterior ring, in order.
- Validation errors for coordinate mismatches include file name, feature index, feature ID, referenced node ID, node coordinate, and the actual edge/ring coordinate for actionable debugging.
- New standalone module `geometry_mapping_validator.py` (pure Python, no heavy dependencies) provides `run_geometry_mapping_validation`, `validate_edge_node_mapping`, `validate_zone_node_mapping`, and `build_node_coord_index`.
- Added comprehensive test coverage in `tests/unit_tests/test_geometry_mapping_validator.py`.

### 0.3.7 - 2026-04-29
- Added upfront null/NaN placeholder detection before schema validation, including support for string placeholders such as `"null"` and `"nan"` in feature `properties`.
- Changed `issues` behavior to return all detected per-feature schema issues (not only a single best issue per feature).
- Suppressed noisy `AnyOf` summary messages when more specific field-level errors exist for the same feature.
- Improved human-readable validation messages for enum/type failures with clearer field-level context and actionable remediation text.
- Updated enum formatting to use compact previews for long value lists (pipe-separated values with `and N more` suffix).
- Added new regression coverage for `tests/assets/issue_3297.zip` and updated related unit test expectations for new message formats and nullish precheck flow.

### 0.3.6 - 2026-04-10
- Fixed https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/3469
- Added regression coverage for `tests/assets/task_3469.zip` to assert the exact per-feature `issues` payload: `"null" is not one of "down" or "up"` on `FIFA_sidewalks.edges.geojson` feature index `0`.
- Aligned package dependency pins by updating `setup.py` to `jsonschema_rs==0.33.0` (matching `requirements.txt`).

### 0.3.5 - 2026-03-16
- Fixed filename-based schema selection to use exact dataset suffixes such as `.nodes.geojson`, `.edges.geojson`, and the legacy `.nodes.OSW.geojson` form instead of loose substring matching.
- Prevented false schema selection for filenames with misleading prefixes such as `gs_metaline_falls_uga.nodes.geojson` and `gs_yarrow_point.edges.geojson`.
- Updated extracted dataset filename validation to enforce the same suffix-based rules and reject glued names such as `roadEdges.geojson`.
- Added regression coverage for suffix-based filename matching and refreshed the README to document current ZIP input, validation output, and supported filename patterns.

### 0.3.4 - 2026-02-04
- Update leaf_cycle enums in 0.3 lines/points/polygons schemas and add coverage for the new allowed values.
- Add unit tests that validate acceptance/rejection of leaf_cycle values with the 0.3 schemas.

### 0.3.3 - 2026-01-15
- Clarified unsupported-file messaging to show allowed patterns as `*.{edges, nodes, points, lines, zones, polygons}.geojson`.
- Structure-level validation errors now report the uploaded filename (ZIP) instead of the temp extraction directory; added coverage.
- Added tests for the additional-properties hint and refreshed the unit test overview counts.
- Fixed [Task-2817](https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/2817)
- Fixed [Issue-2844](https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/2844)

### 0.3.2 - 2025-12-15
- Reject non-OSW GeoJSON files (anything beyond points/nodes/edges/lines/polygons/zones) with a clear error; added unit coverage for unsupported files and extension validation paths.
- Clarified extension handling expectations: external extension ZIPs are now considered invalid inputs in tests.
- Added a detailed scenario summary (`unit_test_overview.md`) and renamed log-oriented tests for clarity; removed noisy traceback printing on unexpected validation errors.

### 0.3.1 - 2025-12-15
- Restored custom field support across schemas (CustomNode/Edge/Zone) while aligning required fields with original behavior.
- Relaxed edges/zones global required lists to let custom features omit `highway` (kept in branch-specific schemas).
- Enhanced 0.2 compatibility guard: allow `ext:` on nodes, block custom content per dataset with specific messages (e.g., Custom Edge/Point/Polygon), and reject non-point `ext:`.
- Added schema parity tests and fixtures for custom feature branches and 0.2 vs 0.3 behavior, including guard reason checks.
- Improved diff tooling/reporting and parity fixtures to cover custom scenarios.

### 0.3.0
- Default to OSW 0.3 dataset-specific schemas (edges, lines, nodes, points, polygons, zones) with filename-driven selection; removed legacy monolithic/geometry schema files.
- Enforce the six canonical OSW 0.3 filenames inside datasets; reject non-standard names and detect duplicates/missing required files (with new unit tests).
- Validation now ignores `$schema` hints and does not fall back to geometry typing; line schema is the final fallback when filenames give no hint.
- Expanded test coverage for extension read failures, invalid extension ID extraction, `_w_id` missing in zones, cleanup edge cases, and required-file detection.

### 0.2.15
- Update the base schema to make the $schema key is required
- Added unit test cases for that


### 0.2.14
- Improved GeoJSON parse error reporting with detailed file, line, and column context.
- Added unit tests covering JSON parsing and file read failure scenarios.
- Capped duplicate `_id` validation messages default it to first 20 values while reporting the total duplicate count to avoid excessively large issue payloads.
- Added a new unit test that verifies duplicate ID logging trims the displayed IDs to 20 while reporting the total number of duplicates.

### 0.2.13
- Updated Schema

### 0.2.12

#### Added
- Per-geometry schema support: auto-picks Point/LineString/Polygon schemas with sensible defaults.
- Structured per-feature **issues** output (former “fixme”): one best, human-friendly message per feature.
- Friendly error formatter:
  - Compacts `Enum` errors.
  - Summarizes `anyOf` by unioning required keys → “must include one of: …”.
- `_feature_index_from_error()` to reliably extract `feature_index` from `jsonschema_rs` error paths.
- `_get_colset()` utility for safe set extraction with diagnostics for missing columns.
- Unit tests covering helpers, schema selection, and issues aggregation.

#### Changed
- `validate()` now **streams** `jsonschema_rs` errors; legacy `errors` list remains but is capped by `max_errors`.
- `ValidationResult` now includes `issues`.
- Schema selection prefers geometry from the first feature; falls back to filename heuristics (`nodes/points`, `edges/lines`, `zones/polygons`).

#### Fixed
- Robust GeoJSON/extension handling:
  - Safe fallback to index when `_id` is missing.
  - Non-serializable property detection in extensions (with clear messages).
- Safer flattening of `_w_id` (list-like) for zone validations.

#### Migration Notes
- Prefer consuming `ValidationResult.issues` for per-feature UX and tooling.

### 0.2.11

- Fixed [BUG-2065](https://dev.azure.com/TDEI-UW/TDEI/_workitems/edit/2065/)
- Added functionality to catch serialization errors
- Added unit test cases for that
- Added test file `test_serialization_error.zip` to test the serialization error

### 0.2.10

- Added limit the message error when u_id and v_id are missing
- Added Unit test cases for missing u_id and v_id

### 0.2.8

- Fixed geopands version to `0.14.4`.
- Latest geopands version `0.10.0` is not compatible and failing to parse the zones.
- Added unit test cases for valid and invalid zone files

### 0.2.7

- Switch to `jsonschema_rs` for performance enhancement, instead of `jsonschema` package
- Refactor code for improve memory utilization
- Added garbage collector

### 0.2.6

- Add garbage collection to free up memory after validation

### 0.2.5

- Updated geopandas package

### 0.2.3

- Performance improvement if there are any errors

### 0.2.2

- Added functionality to get the specific number of errors
  ```
  validator = OSWValidation(zipfile_path=<ZIP_FILE_PATH>)
  result = validator.validate() // will return only first 20 errors by default
  result = validator.validate(max_errors=10) // will return only first 10 errors
  ```

### 0.2.1

- Updated zipfile_handler
- Fixed "No .geojson files found in the specified directory or its subdirectories." issue

### 0.2.0

- Updated schema file to OSW 0.2
- Added create_zip method to ZipFileHandler
- Made all OSW files optional
- Added additional validation steps based on the OSW network properties
- Add external extensions to ExtractedDataValidator
- Validate external extensions against basic Open Geospatial Consortium (OGC) standards
- Aggregate schema errors and data integrity errors separately before returning errors to user

### 0.0.5

- Support for multi-level geojson file
- Now handles the following two folder structures when unzipped abc.zip
    1. abc\{nodes, edges, points}.geojson
    2. {nodes, edges, points}.geojson

### 0.0.4

- Points are not required for a valid OSW dataset

### 0.0.3

- Added schema file to package

### 0.0.2

- Updated package Unit test cases.
- Updated README file

### 0.0.1

- Initial version of python_osw_validation package.
