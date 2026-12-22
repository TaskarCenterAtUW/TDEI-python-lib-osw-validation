import os
import gc
import json
import math
import numbers
import re
from typing import Dict, Any, Optional, List, Tuple
import geopandas as gpd
import jsonschema_rs

from .zipfile_handler import ZipFileHandler
from .config import (
    DEFAULT_COORDINATE_PRECISION,
    DEFAULT_MAX_GEOMETRY_VERTICES,
    ValidationConfig,
)
from .extracted_data_validator import ExtractedDataValidator, OSW_DATASET_FILES, dataset_key_for_filename
from .version import __version__
from .helpers import (
    _add_additional_properties_hint,
    _err_kind,
    _feature_index_from_error,
    _pretty_message,
    _read_geojson_without_ext,
    _geojson_features_exceeding_coordinate_precision,
    iter_specific_errors,
)

SCHEMA_PATH = os.path.join(os.path.dirname(__file__), 'schema')
DATASET_KEYS = ("edges", "lines", "nodes", "points", "polygons", "zones")
DEFAULT_SCHEMA_VERSION = "0.4"


def _dataset_schemas_for(schema_file_version: str) -> Dict[str, str]:
    return {
        key: os.path.join(SCHEMA_PATH, f'opensidewalks.{key}.schema-{schema_file_version}.json')
        for key in DATASET_KEYS
    }


# Dataset version declared in `$schema` -> bundled schema files. 0.2 has no files
# of its own: it is checked against 0.3 plus `_contains_disallowed_features_for_02`.
DATASET_SCHEMAS_BY_VERSION = {
    "0.2": _dataset_schemas_for("0.3"),
    "0.3": _dataset_schemas_for("0.3"),
    "0.4": _dataset_schemas_for("0.4"),
}
DEFAULT_DATASET_SCHEMAS = DATASET_SCHEMAS_BY_VERSION[DEFAULT_SCHEMA_VERSION]
_SCHEMA_VERSION_RE = re.compile(r'/opensidewalks/(\d+\.\d+)/', re.IGNORECASE)

COORDINATE_PRECISION_REMEDY = (
    "Reduce them to at most {limit} decimal places; "
    "you can use the OSW data wizard tool to clean this up."
)
NULLISH_VALUE_REMEDY = (
    "Null/NaN placeholders are not allowed; provide a valid value or remove this "
    "property. You can use the OSW data wizard tool to clean this up."
)
MAX_GEOMETRY_VERTICES = DEFAULT_MAX_GEOMETRY_VERTICES
VERTEX_LIMIT_DATASETS = frozenset({"edges", "lines", "polygons", "zones"})


class ValidationResult:
    """Container for validation outcome.

    * `errors`: high-level, human-readable strings (legacy behavior).
    * `issues`: per-feature schema problems (former `fixme`), each item:
        { 'filename': str, 'feature_index': Optional[int], 'error_message': List[str] }
    """

    def __init__(self, is_valid: bool, errors: Optional[List[str]] = None,
                 issues: Optional[List[Dict[str, Any]]] = None):
        self.is_valid = is_valid
        if len(errors) == 0:
            self.errors = None
        else:
            self.errors = errors
        self.issues = issues


class OSWValidation:
    default_schema_file_path_03 = os.path.join(SCHEMA_PATH, 'opensidewalks.schema-0.3.json')
    default_schema_file_path_04 = os.path.join(SCHEMA_PATH, 'opensidewalks.schema-0.4.json')

    # per-geometry defaults
    default_point_schema = DEFAULT_DATASET_SCHEMAS['points']
    default_line_schema = DEFAULT_DATASET_SCHEMAS['edges']
    default_polygon_schema = DEFAULT_DATASET_SCHEMAS['zones']

    def __init__(
            self,
            zipfile_path: str,
            schema_file_path=None,
            schema_paths: Optional[Dict[str, str]] = None,
            point_schema_path: Optional[str] = None,
            line_schema_path: Optional[str] = None,
            polygon_schema_path: Optional[str] = None,
            config: Optional[ValidationConfig] = None,
    ):
        self.zipfile_path = zipfile_path
        self.extracted_dir: Optional[str] = None
        self.errors: List[str] = []
        # per-feature schema issues (formerly `fixme`)
        self.issues: List[Dict[str, Any]] = []
        # dataset key ('edges') -> the GeoJSON filename it was read from
        self.dataset_filenames: Dict[str, str] = {}
        if config is not None and not isinstance(config, ValidationConfig):
            raise TypeError("config must be a ValidationConfig instance.")
        self.config = config or ValidationConfig()

        # Legacy single schema (if set, used for all)
        self.schema_file_path = schema_file_path  # may be None

        # Dataset-specific schemas (override via schema_paths). These are the paths
        # used when a file declares no known version; overrides apply to every version.
        self._schema_path_overrides = {k: v for k, v in (schema_paths or {}).items() if v}
        self._line_schema_override = line_schema_path or self._schema_path_overrides.get('edges')
        self.dataset_schema_paths = {**DEFAULT_DATASET_SCHEMAS, **self._schema_path_overrides}

        # Per-geometry schemas (with defaults)
        self.point_schema_path = point_schema_path or self.dataset_schema_paths['points']
        self.line_schema_path = line_schema_path or self.dataset_schema_paths['edges']
        self.polygon_schema_path = polygon_schema_path or self.dataset_schema_paths['zones']

    # ----------------------------
    # Utilities & helpers
    # ----------------------------
    def log_errors(self, message: str, filename: Optional[str] = None, feature_index: Optional[int] = None):
        """Helper to log errors in a consistent format."""
        self.errors.append(message)
        self.issues.append({
            'filename': filename,
            'feature_index': feature_index,
            'error_message': message,
        })

    def _dataset_filename(self, dataset_name: Optional[str]) -> Optional[str]:
        """Resolve a dataset key to the file it was read from.

        Errors always name a real file ('opensidewalks.edges.geojson'), never the
        internal dataset key ('edges'). Names that are already filenames, such as
        external extensions, pass through unchanged.
        """
        if dataset_name is None:
            return None
        return self.dataset_filenames.get(dataset_name, dataset_name)

    def _check_coordinate_precision(self, file_paths, max_errors: int = 20) -> bool:
        """Log an error per feature whose coordinates exceed the precision limit.

        Returns True when every file is within the limit.
        """
        is_valid = True
        for file_path in file_paths:
            filename = os.path.basename(str(file_path))
            try:
                offending = _geojson_features_exceeding_coordinate_precision(
                    str(file_path),
                    self.config.coordinate_precision,
                )
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                # Existing parsing and schema validation own all functional errors.
                continue
            for feature_index in offending:
                is_valid = False
                location = (
                    f"Feature {feature_index} in '{filename}'"
                    if feature_index is not None
                    else f"'{filename}'"
                )
                self.log_errors(
                    message=(
                        f"{location} contains coordinates with more than "
                        f"{self.config.coordinate_precision} decimal places. "
                        + COORDINATE_PRECISION_REMEDY.format(
                            limit=self.config.coordinate_precision
                        )
                    ),
                    filename=filename,
                    feature_index=feature_index,
                )
                if len(self.errors) >= max_errors:
                    return False
        return is_valid

    # add this small helper inside OSWValidation (near other helpers)
    def _get_colset(self, gdf: Optional[gpd.GeoDataFrame], col: str, filekey: str) -> set:
        """Return set of a column if present; else log and return empty set."""
        if gdf is None:
            return set()
        filename = self._dataset_filename(filekey)
        if col not in gdf.columns:
            self.log_errors(f"Missing required column '{col}' in {filename}.", filename, None)
            return set()
        try:
            return set(gdf[col].dropna())
        except Exception:
            # If non-hashable entries sneak in, coerce to str to keep moving
            try:
                return set(map(str, gdf[col].dropna()))
            except Exception:
                self.log_errors(f"Could not create set for column '{col}' in {filename}.", filename, None)
                return set()

    # ----------------------------
    # Geometry mapping helpers
    # ----------------------------

    def _coords_match(self, c1: tuple, c2: tuple) -> bool:
        return c1 == c2

    def _build_node_coord_map(self, nodes_df: gpd.GeoDataFrame) -> Dict[Any, tuple]:
        """Return {node_id: (lon, lat)} from a nodes GeoDataFrame."""
        coord_map: Dict[Any, tuple] = {}
        for _, row in nodes_df.iterrows():
            try:
                nid = row['_id']
            except KeyError:
                continue
            geom = row.geometry
            if nid is not None and geom is not None and geom.geom_type == 'Point':
                coord_map[nid] = (geom.x, geom.y)
        return coord_map

    def _validate_edge_geometry_mapping(
        self,
        edges_df: Optional[gpd.GeoDataFrame],
        node_coord_map: Dict[Any, tuple],
        max_errors: int,
    ) -> None:
        """Verify edge start/end coordinates match their _u_id/_v_id node geometries."""
        if edges_df is None or not node_coord_map:
            return

        has_u_id = '_u_id' in edges_df.columns
        has_v_id = '_v_id' in edges_df.columns
        if not (has_u_id or has_v_id):
            return

        for feat_idx, row in edges_df.iterrows():
            if len(self.errors) >= max_errors:
                break

            geom = row.geometry
            if geom is None or geom.geom_type != 'LineString':
                continue

            coords = list(geom.coords)
            if not coords:
                continue

            try:
                edge_id = row['_id']
            except KeyError:
                edge_id = feat_idx

            if has_u_id:
                try:
                    u_id = row['_u_id']
                except KeyError:
                    u_id = None
                if u_id is not None and u_id in node_coord_map:
                    node_coord = node_coord_map[u_id]
                    edge_start = (coords[0][0], coords[0][1])
                    if not self._coords_match(edge_start, node_coord):
                        self.log_errors(
                            message=(
                                f"edges id '{edge_id}' : "
                                f"start coordinate {edge_start} does not match "
                                f"node id '{u_id}' coordinate {node_coord} (_u_id mismatch)."
                            ),
                            filename=self._dataset_filename('edges'),
                            feature_index=feat_idx,
                        )

            if len(self.errors) >= max_errors:
                break

            if has_v_id:
                try:
                    v_id = row['_v_id']
                except KeyError:
                    v_id = None
                if v_id is not None and v_id in node_coord_map:
                    node_coord = node_coord_map[v_id]
                    edge_end = (coords[-1][0], coords[-1][1])
                    if not self._coords_match(edge_end, node_coord):
                        self.log_errors(
                            message=(
                                f"edges id '{edge_id}' : "
                                f"end coordinate {edge_end} does not match "
                                f"node id '{v_id}' coordinate {node_coord} (_v_id mismatch)."
                            ),
                            filename=self._dataset_filename('edges'),
                            feature_index=feat_idx,
                        )

    def _validate_zone_geometry_mapping(
        self,
        zones_df: Optional[gpd.GeoDataFrame],
        node_coord_map: Dict[Any, tuple],
        max_errors: int,
    ) -> None:
        """Verify each _w_id node coordinate is a vertex of the zone's polygon exterior ring."""
        if zones_df is None or not node_coord_map:
            return

        if '_w_id' not in zones_df.columns:
            return

        for feat_idx, row in zones_df.iterrows():
            if len(self.errors) >= max_errors:
                break

            geom = row.geometry
            if geom is None or geom.geom_type != 'Polygon':
                continue

            try:
                zone_id = row['_id']
            except KeyError:
                zone_id = feat_idx

            ring_coords = {(c[0], c[1]) for c in geom.exterior.coords}

            try:
                w_ids = row['_w_id']
            except KeyError:
                continue

            if w_ids is None:
                continue
            if not isinstance(w_ids, (list, tuple)):
                w_ids = [w_ids]

            for w_id in w_ids:
                if len(self.errors) >= max_errors:
                    break
                if w_id is None or w_id not in node_coord_map:
                    continue
                node_coord = node_coord_map[w_id]
                if not any(self._coords_match(node_coord, rc) for rc in ring_coords):
                    self.log_errors(
                        message=(
                            f"zones id '{zone_id}' : "
                            f"node id '{w_id}' coordinate {node_coord} is not a vertex "
                            f"of the zone polygon geometry (_w_id coordinate mismatch)."
                        ),
                        filename=self._dataset_filename('zones'),
                        feature_index=feat_idx,
                    )

    @staticmethod
    def _ring_vertex_count(ring) -> int:
        coords = list(ring.coords)
        if len(coords) > 1 and coords[0] == coords[-1]:
            return len(coords) - 1
        return len(coords)

    def _geometry_vertex_count(self, geom) -> int:
        """Count line and polygon vertices, excluding polygon ring closure coordinates."""
        if geom is None:
            return 0
        if geom.geom_type == 'LineString':
            return len(geom.coords)
        if geom.geom_type == 'Polygon':
            return self._ring_vertex_count(geom.exterior) + sum(
                self._ring_vertex_count(ring) for ring in geom.interiors
            )
        if geom.geom_type in {'MultiLineString', 'MultiPolygon', 'GeometryCollection'}:
            return sum(self._geometry_vertex_count(part) for part in geom.geoms)
        return 0

    def _validate_geometry_vertex_limit(
        self,
        gdf: Optional[gpd.GeoDataFrame],
        dataset_name: str,
        max_errors: int,
    ) -> None:
        """Report line or polygon features exceeding the configured vertex limit."""
        if gdf is None:
            return

        for feature_index, row in gdf.iterrows():
            if len(self.errors) >= max_errors:
                break

            vertex_count = self._geometry_vertex_count(row.geometry)
            if vertex_count <= self.config.max_geometry_vertices:
                continue

            feature_id = row.get('_id', feature_index)
            if self._is_nullish_value(feature_id):
                feature_id = feature_index
            filename = self._dataset_filename(dataset_name)
            self.log_errors(
                message=(
                    f"Feature '{feature_id}' in '{filename}' contains {vertex_count} geometry vertices. "
                    f"Maximum allowed is {self.config.max_geometry_vertices}."
                ),
                filename=filename,
                feature_index=feature_index,
            )

    def _geometry_coordinate_pairs(self, geometry) -> List[tuple]:
        """Return two-dimensional coordinate pairs from line and polygon geometries."""
        if geometry is None or geometry.is_empty:
            return []
        if geometry.geom_type in {'LineString', 'LinearRing'}:
            return [(coordinate[0], coordinate[1]) for coordinate in geometry.coords]
        if geometry.geom_type == 'Polygon':
            coordinates = self._geometry_coordinate_pairs(geometry.exterior)
            for ring in geometry.interiors:
                coordinates.extend(self._geometry_coordinate_pairs(ring))
            return coordinates
        if geometry.geom_type in {'MultiLineString', 'MultiPolygon', 'GeometryCollection'}:
            return [
                coordinate
                for part in geometry.geoms
                for coordinate in self._geometry_coordinate_pairs(part)
            ]
        return []

    def _validate_collapsed_geometries(
        self,
        gdf: Optional[gpd.GeoDataFrame],
        dataset_name: str,
        max_errors: int,
    ) -> set:
        """Report line or polygon features whose coordinates all share one location."""
        collapsed_indexes = set()
        if gdf is None:
            return collapsed_indexes

        for feature_index, row in gdf.iterrows():
            geometry = row.geometry
            coordinates = self._geometry_coordinate_pairs(geometry)
            if len(coordinates) < 2 or len(set(coordinates)) != 1:
                continue

            if geometry.geom_type in {'LineString', 'MultiLineString'}:
                geometry_problem = 'zero-length'
            elif geometry.geom_type in {'Polygon', 'MultiPolygon'}:
                geometry_problem = 'zero-area'
            else:
                continue

            collapsed_indexes.add(feature_index)
            allow_zero_length_line = (
                self.config.allow_zero_length_lines
                and geometry.geom_type == 'LineString'
                and dataset_name not in {"nodes", "points", "polygons", "zones"}
            )
            if allow_zero_length_line:
                continue
            if len(self.errors) >= max_errors:
                continue

            feature_id = row.get('_id', feature_index)
            if self._is_nullish_value(feature_id):
                feature_id = feature_index
            filename = self._dataset_filename(dataset_name)
            self.log_errors(
                message=(
                    f"Feature '{feature_id}' in '{filename}' has {geometry_problem} geometry "
                    "because all coordinates are identical."
                ),
                filename=filename,
                feature_index=feature_index,
            )

        return collapsed_indexes

    def _schema_key_from_text(self, text: Optional[str]) -> Optional[str]:
        """Return dataset key from exact filename suffixes only."""
        if not text:
            return None

        basename = os.path.basename(text).lower()
        for key in self.dataset_schema_paths:
            if (
                    basename == f"{key}.geojson"
                    or basename.endswith(f".{key}.geojson")
            ):
                return key

        return None

    def _schema_key_from_schema_url(self, schema_url: Any) -> Optional[str]:
        if not isinstance(schema_url, str):
            return None

        lower_url = schema_url.lower()
        for key in self.dataset_schema_paths:
            if lower_url.endswith(f"/{key}.schema.json"):
                return key
        return None

    def _declared_schema_version(self, schema_url: Any) -> Optional[str]:
        """Return the supported OSW version in `$schema`, or None if missing or unknown."""
        if isinstance(schema_url, str):
            match = _SCHEMA_VERSION_RE.search(schema_url)
            if match and match.group(1) in DATASET_SCHEMAS_BY_VERSION:
                return match.group(1)
        return None

    def _schema_version_from_url(self, schema_url: Any) -> str:
        """Return the supported OSW version declared by `$schema`.

        A missing or unknown version falls back to the default, whose schema then
        reports the bad `$schema` value itself.
        """
        return self._declared_schema_version(schema_url) or DEFAULT_SCHEMA_VERSION

    def _check_same_schema(self, file_paths) -> bool:
        """Log an error when the dataset files are checked against different OSW schemas.

        What counts is the schema, not the declared version: 0.2 and 0.3 share the
        bundled 0.3 schemas, so they may be mixed. Files with a schema override do not
        use the bundled schemas and are skipped. So are unreadable files and missing or
        unknown versions: parsing and schema validation report those.
        """
        if self.schema_file_path:
            return True

        files_by_version: Dict[str, List[str]] = {}
        for file_path in file_paths:
            if self._schema_key_from_text(str(file_path)) in self._schema_path_overrides:
                continue
            try:
                with open(str(file_path), 'r', encoding='utf-8') as file:
                    data = json.load(file)
            except (OSError, ValueError):
                continue
            version = self._declared_schema_version(data.get('$schema')) if isinstance(data, dict) else None
            if version:
                files_by_version.setdefault(version, []).append(os.path.basename(str(file_path)))

        if len({DATASET_SCHEMAS_BY_VERSION[version]['edges'] for version in files_by_version}) <= 1:
            return True

        found = "; ".join(
            f"{version} in {', '.join(sorted(files_by_version[version]))}"
            for version in sorted(files_by_version)
        )
        self.log_errors(
            message=(
                "All files in a dataset must use the same OSW schema. 0.4 files cannot be mixed "
                f"with 0.2 or 0.3 files. Found {found}. Update '$schema' so they match and retry again."
            ),
            filename=os.path.basename(self.zipfile_path) if self.zipfile_path else None,
            feature_index=None,
        )
        return False

    def _is_nullish_value(self, value: Any) -> bool:
        if value is None:
            return True
        return isinstance(value, numbers.Real) and math.isnan(value)

    def _collect_nullish_property_paths(self, obj: Any, prefix: str = "") -> List[Tuple[str, Any]]:
        paths: List[Tuple[str, Any]] = []
        if isinstance(obj, dict):
            for key, value in obj.items():
                next_prefix = f"{prefix}.{key}" if prefix else str(key)
                paths.extend(self._collect_nullish_property_paths(value, next_prefix))
            return paths
        if isinstance(obj, list):
            for idx, value in enumerate(obj):
                next_prefix = f"{prefix}[{idx}]" if prefix else f"[{idx}]"
                paths.extend(self._collect_nullish_property_paths(value, next_prefix))
            return paths
        if self._is_nullish_value(obj):
            paths.append((prefix or "value", obj))
        return paths

    def _collect_nullish_extension_property_paths(self, props: Dict[str, Any]) -> List[Tuple[str, Any]]:
        paths: List[Tuple[str, Any]] = []
        for key, value in props.items():
            if isinstance(key, str) and key.startswith("ext:"):
                paths.extend(self._collect_nullish_property_paths(value, key))
        return paths

    def _contains_disallowed_features_for_02(self, geojson_data: Dict[str, Any]) -> set:
        """Detect Tree coverage or Custom content in legacy 0.2 datasets.

        Returns a set of reason tags, e.g. {"tree", "custom_ext", "custom_token"}.
        Empty set means no 0.2-only violations detected.
        """
        reasons = set()
        for feat in geojson_data.get("features", []):
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            geom_type = geom.get("type") if isinstance(geom, dict) else None
            is_point = isinstance(geom_type, str) and geom_type.lower() == "point"

            val = props.get("natural")
            if isinstance(val, str) and val.strip().lower() in {"tree", "wood"}:
                reasons.add("tree")
            if any(k in props for k in ("leaf_cycle", "leaf_type")):
                reasons.add("tree")
            for k, v in props.items():
                target = ""
                if isinstance(v, str):
                    target = v.lower()
                elif isinstance(k, str):
                    target = k.lower()
                if any(tok in target for tok in ["custom point", "custom_point", "custompoint",
                                                 "custom line", "custom_line", "customline",
                                                 "custom polygon", "custom_polygon", "custompolygon"]):
                    reasons.add("custom_token")
        return reasons

    # ----------------------------
    # Schema selection
    # ----------------------------

    def load_osw_schema(self, schema_path: str) -> Dict[str, Any]:
        """Load OSW Schema"""
        try:
            with open(schema_path, 'r') as file:
                return json.load(file)
        except Exception as e:
            self.log_errors(
                message=f'Invalid or missing schema file: {e}',
                filename=schema_path,
                feature_index=None
            )
            raise Exception(f'Invalid or missing schema file: {e}')

    def are_ids_unique(self, gdf):
        """Check for duplicate values in the _id field"""
        duplicates = gdf[gdf.duplicated('_id', keep=False)]['_id'].unique()
        is_valid = len(duplicates) == 0
        return is_valid, list(duplicates)

    def pick_schema_for_file(self, file_path: str, geojson_data: Dict[str, Any]) -> str:
        if self.schema_file_path:
            return self.schema_file_path

        schema_url = geojson_data.get('$schema')
        schema_key = (
            self._schema_key_from_text(os.path.basename(file_path))
            or self._schema_key_from_schema_url(schema_url)
        )
        version_schemas = DATASET_SCHEMAS_BY_VERSION[self._schema_version_from_url(schema_url)]
        if schema_key:
            return self._schema_path_overrides.get(schema_key) or version_schemas[schema_key]

        return self._line_schema_override or version_schemas['edges']

    # ----------------------------
    # Core validation entrypoint
    # ----------------------------
    def validate(self, max_errors=20) -> ValidationResult:
        def _finalize(is_valid: bool, errors: Optional[List[str]] = None) -> ValidationResult:
            final_errors = self.errors if errors is None else errors
            final_errors = (final_errors or [])[:max_errors]
            final_issues = (self.issues or [])[:max_errors]
            return ValidationResult(is_valid, final_errors, final_issues)

        zip_handler = None
        OSW_DATASET: Dict[str, Optional[gpd.GeoDataFrame]] = {}
        validator = None
        try:
            # Extract the zipfile
            zip_handler = ZipFileHandler(self.zipfile_path)
            self.extracted_dir = zip_handler.extract_zip()

            if not self.extracted_dir:
                self.log_errors(
                    message=zip_handler.error,
                    filename=self.zipfile_path,
                    feature_index=None
                )
                return _finalize(False)

            # Validate the folder structure
            validator = ExtractedDataValidator(self.extracted_dir)
            if not validator.is_valid():
                upload_name = os.path.basename(self.zipfile_path) if self.zipfile_path else self.extracted_dir
                self.log_errors(
                    message=validator.error,
                    filename=upload_name,
                    feature_index=None
                )
                return _finalize(False)

            # Remember which file each dataset key came from, so every error can
            # name a real file instead of the internal key.
            self.dataset_filenames = {}
            for file in getattr(validator, 'files', []) or []:
                basename = os.path.basename(str(file))
                dataset_key = dataset_key_for_filename(basename)
                if dataset_key:
                    self.dataset_filenames[dataset_key] = basename

            if not self._check_same_schema(getattr(validator, 'files', []) or []):
                return _finalize(False)

            if not self._check_coordinate_precision(
                list(getattr(validator, 'files', []) or [])
                + list(getattr(validator, 'externalExtensions', []) or []),
                max_errors=max_errors,
            ):
                return _finalize(False)

            # Per-file schema validation → populate self.issues (fixme-like)
            for file in validator.files:
                file_path = os.path.join(file)
                if not self.validate_osw_errors(file_path=str(file_path), max_errors=max_errors):
                    # mirror legacy behavior: stop early when we hit the cap
                    break

            if self.errors:
                return _finalize(False)

            # Load GeoDataFrames for integrity checks
            for file in validator.files:
                file_path = os.path.join(file)
                osw_file = dataset_key_for_filename(os.path.basename(file_path))
                try:
                    gdf = _read_geojson_without_ext(file_path)
                except Exception as e:
                    self.log_errors(
                        message=f"Failed to read '{os.path.basename(file_path)}' as GeoJSON: {e}",
                        filename=os.path.basename(file_path),
                        feature_index=None
                    )
                    gdf = None
                if osw_file:
                    OSW_DATASET[osw_file] = gdf

            # Are all id's unique in each file?
            for osw_file, gdf in OSW_DATASET.items():
                if gdf is None:
                    continue
                is_valid, duplicates = self.are_ids_unique(gdf)
                if not is_valid:
                    total_duplicates = len(duplicates)
                    displayed = ', '.join(map(str, duplicates[:max_errors]))
                    filename = self._dataset_filename(osw_file)
                    if total_duplicates > max_errors:
                        message = (f"Duplicate _id's found in {filename}: showing first {max_errors} "
                                   f"of {total_duplicates} duplicates: {displayed}")
                    else:
                        message = f"Duplicate _id's found in {filename}: {displayed}"
                    self.log_errors(
                        message=message,
                        filename=filename,
                        feature_index=None
                    )

            # Create sets of node id's and foreign keys to be used in validation
            nodes_df = OSW_DATASET.get('nodes')
            edges_df = OSW_DATASET.get('edges')
            zones_df = OSW_DATASET.get('zones')

            node_ids = self._get_colset(nodes_df, '_id', 'nodes') if nodes_df is not None else set()
            node_ids_edges_u = self._get_colset(edges_df, '_u_id', 'edges') if edges_df is not None else set()
            node_ids_edges_v = self._get_colset(edges_df, '_v_id', 'edges') if edges_df is not None else set()

            # zones: _w_id is list-like per feature → flatten safely
            if zones_df is not None:
                if '_w_id' in zones_df.columns:
                    vals = zones_df['_w_id'].dropna().tolist()
                    node_ids_zones_w = set(
                        item
                        for sub in vals
                        for item in (sub if isinstance(sub, (list, tuple)) else [sub])
                    )
                else:
                    zones_filename = self._dataset_filename('zones')
                    self.log_errors(
                        f"Missing required column '_w_id' in {zones_filename}.",
                        zones_filename,
                        None,
                    )
                    node_ids_zones_w = set()
            else:
                node_ids_zones_w = set()

            # Cross-file integrity checks (only when we have the prerequisite sets)
            if node_ids and node_ids_edges_u:
                unmatched = node_ids_edges_u - node_ids
                if unmatched:
                    unmatched_list = list(unmatched)
                    num_unmatched = len(unmatched_list)
                    limit = min(num_unmatched, max_errors)
                    displayed_unmatched = ', '.join(map(str, unmatched_list[:limit]))
                    self.log_errors(
                        message=(f"All _u_id's in edges should be part of _id's mentioned in nodes. "
                                 f"Showing {max_errors if num_unmatched > max_errors else 'all'} out of {num_unmatched} "
                                 f"unmatched _u_id's: {displayed_unmatched}"),
                        filename=self._dataset_filename('edges'),
                        feature_index=None
                    )

            if node_ids and node_ids_edges_v:
                unmatched = node_ids_edges_v - node_ids
                if unmatched:
                    unmatched_list = list(unmatched)
                    num_unmatched = len(unmatched_list)
                    limit = min(num_unmatched, max_errors)
                    displayed_unmatched = ', '.join(map(str, unmatched_list[:limit]))
                    self.log_errors(
                        message=(f"All _v_id's in edges should be part of _id's mentioned in nodes. "
                                 f"Showing {max_errors if num_unmatched > max_errors else 'all'} out of {num_unmatched} "
                                 f"unmatched _v_id's: {displayed_unmatched}"),
                        filename=self._dataset_filename('edges'),
                        feature_index=None
                    )

            if node_ids and node_ids_zones_w:
                unmatched = node_ids_zones_w - node_ids
                if unmatched:
                    unmatched_list = list(unmatched)
                    num_unmatched = len(unmatched_list)
                    limit = min(num_unmatched, max_errors)
                    displayed_unmatched = ', '.join(map(str, unmatched_list[:limit]))
                    self.log_errors(
                        message=(f"All _w_id's in zones should be part of _id's mentioned in nodes. "
                                 f"Showing {max_errors if num_unmatched > max_errors else 'all'} out of {num_unmatched} "
                                 f"unmatched _w_id's: {displayed_unmatched}"),
                        filename=self._dataset_filename('zones'),
                        feature_index=None
                    )

            # Geometry mapping: coordinate consistency using already-loaded GeoDataFrames
            if nodes_df is not None and len(self.errors) < max_errors:
                node_coord_map = self._build_node_coord_map(nodes_df)
                if node_coord_map:
                    self._validate_edge_geometry_mapping(edges_df, node_coord_map, max_errors)
                    self._validate_zone_geometry_mapping(zones_df, node_coord_map, max_errors)

            # Geometry validation: check geometry type and SFA validity
            for osw_file, gdf in OSW_DATASET.items():
                if gdf is None:
                    continue
                collapsed_indexes = self._validate_collapsed_geometries(gdf, osw_file, max_errors)
                if osw_file in VERTEX_LIMIT_DATASETS and len(self.errors) < max_errors:
                    self._validate_geometry_vertex_limit(gdf, osw_file, max_errors)
                expected_geom = OSW_DATASET_FILES.get(osw_file, {}).get('geometry')
                if expected_geom:
                    invalid_geojson = gdf[
                        (gdf.geometry.type != expected_geom) | (gdf.is_valid == False)
                        ]
                else:
                    invalid_geojson = gdf[gdf.is_valid == False]

                if collapsed_indexes:
                    invalid_geojson = invalid_geojson.drop(index=collapsed_indexes, errors='ignore')

                if len(invalid_geojson) > 0:
                    # Extract IDs if present, else fallback to index
                    ids_series = invalid_geojson['_id'] if '_id' in invalid_geojson.columns else invalid_geojson.index
                    invalid_ids = list(set(ids_series))
                    num_invalid = len(invalid_ids)
                    limit = min(num_invalid, max_errors)
                    displayed_invalid = ', '.join(map(str, invalid_ids[:limit]))
                    self.log_errors(
                        message=(f"Showing {max_errors if num_invalid > max_errors else 'all'} out of {num_invalid} "
                                 f"invalid geometries in {self._dataset_filename(osw_file)}, "
                                 f"id's of invalid geometries: {displayed_invalid}"),
                        filename=self._dataset_filename(osw_file),
                        feature_index=None
                    )

            # Validate OSW external extensions
            for file in validator.externalExtensions:
                file_path = os.path.join(file)
                file_name = os.path.basename(file)
                try:
                    extensionFile = _read_geojson_without_ext(file_path)
                except Exception as e:
                    self.log_errors(
                        message=f"Failed to read extension '{file_name}' as GeoJSON: {e}",
                        filename=file_name,
                        feature_index=None
                    )
                    continue

                if len(self.errors) < max_errors:
                    self._validate_geometry_vertex_limit(extensionFile, file_name, max_errors)

                collapsed_indexes = self._validate_collapsed_geometries(
                    extensionFile,
                    file_name,
                    max_errors,
                )

                invalid_geojson = extensionFile[extensionFile.is_valid == False]
                if collapsed_indexes:
                    invalid_geojson = invalid_geojson.drop(index=collapsed_indexes, errors='ignore')
                if len(invalid_geojson) > 0:
                    try:
                        invalid_ids = list(set(invalid_geojson.get('_id', invalid_geojson.index)))
                        num_invalid = len(invalid_ids)
                        limit = min(num_invalid, max_errors)
                        displayed_invalid = ', '.join(map(str, invalid_ids[:limit]))
                        self.log_errors(
                            message=(f"Invalid geometries found in extension file `{file_name}`. "
                                     f"Showing {max_errors if num_invalid > max_errors else 'all'} of {num_invalid} "
                                     f"invalid geometry IDs: {displayed_invalid}"),
                            filename=file_name,
                            feature_index=None
                        )
                    except Exception as e:
                        self.log_errors(
                            message=f"Invalid features found in `{file_name}`, but failed to extract IDs: {e}",
                            filename=file_name,
                            feature_index=None
                        )

                # Optional: Test serializability of extension file
                try:
                    for _, row in extensionFile.drop(columns='geometry').iterrows():
                        json.dumps(row.to_dict())
                except Exception as e:
                    self.log_errors(
                        message=f"Extension file `{file_name}` has non-serializable properties: {e}",
                        filename=file_name,
                        feature_index=None
                    )
                    break

            if self.errors:
                return _finalize(False)
            else:
                return _finalize(True, [])

        except Exception as e:
            self.log_errors(
                message=f'Unable to validate: {e}',
                filename=None,
                feature_index=None
            )
            return _finalize(False)
        finally:
            # Cleanup extracted files
            try:
                del OSW_DATASET
            except Exception:
                pass
            if zip_handler:
                zip_handler.remove_extracted_files()

            # Force garbage collection to free memory
            gc.collect()

            # Additional memory cleanup for geopandas dataframes
            if validator:
                try:
                    for osw_file in getattr(validator, 'files', []):
                        if osw_file in locals():
                            del osw_file
                except Exception:
                    pass
                del validator
            gc.collect()

    def load_osw_file(self, graph_geojson_path: str) -> Dict[str, Any]:
        try:
            with open(graph_geojson_path, 'r') as file:
                return json.load(file)
        except json.JSONDecodeError as e:
            filename = os.path.basename(graph_geojson_path)
            self.log_errors(
                message=(
                    f"Failed to parse '{filename}' as valid JSON. "
                    f"{e.msg} (line {e.lineno}, column {e.colno}, char {e.pos})."
                ),
                filename=filename,
                feature_index=None,
            )
            raise
        except OSError as e:
            filename = os.path.basename(graph_geojson_path)
            self.log_errors(
                message=f"Unable to read file '{filename}': {e.strerror or e}",
                filename=filename,
                feature_index=None,
            )
            raise

    def validate_osw_errors(self, file_path: str, max_errors: int) -> bool:
        """Validate one OSW GeoJSON against the appropriate schema (streaming).

        - Keeps legacy `self.errors` capped by `max_errors` (original behavior).
        - While streaming, tracks the *best* error per feature (ranked) and,
          before returning, pushes a single human-friendly message per feature
          into `self.issues` (like your sample: "must include one of: ...").
        """
        try:
            geojson_data = self.load_osw_file(file_path)
        except json.JSONDecodeError:
            return False
        except OSError:
            return False

        filename = os.path.basename(file_path)

        # Upfront guard: reject null/NaN values in free-form extension properties.
        # Schema-owned properties are left to schema validation.
        features = geojson_data.get("features", []) if isinstance(geojson_data, dict) else []
        found_nullish = False
        for idx, feature in enumerate(features):
            if not isinstance(feature, dict):
                continue
            props = feature.get("properties")
            if not isinstance(props, dict):
                continue
            bad_paths = self._collect_nullish_extension_property_paths(props)
            for path, bad_value in bad_paths:
                if len(self.errors) >= max_errors:
                    return False
                found_nullish = True
                rendered = f'"{bad_value}"' if isinstance(bad_value, str) else str(bad_value)
                msg = f"Invalid value at '{path}': {rendered}. {NULLISH_VALUE_REMEDY}"
                self.errors.append(f"Validation error: {msg}")
                self.issues.append({
                    "filename": filename,
                    "feature_index": idx,
                    "error_message": [msg],
                })
        if found_nullish:
            return False

        schema_url = geojson_data.get('$schema')
        if isinstance(schema_url, str) and '0.2/schema.json' in schema_url:
            reasons = self._contains_disallowed_features_for_02(geojson_data)
            if reasons:
                dataset_key = self._schema_key_from_text(file_path) or "data"
                custom_label_map = {
                    "edges": "Custom Edge",
                    "lines": "Custom Line",
                    "polygons": "Custom Polygon",
                    "zones": "Custom Polygon/Zone",
                    "points": "Custom Point",
                    "nodes": "Custom Node",
                }
                parts = []
                if "tree" in reasons:
                    parts.append("Tree coverage")
                if "custom_ext" in reasons or "custom_token" in reasons:
                    parts.append(custom_label_map.get(dataset_key, "Custom content"))
                msg = f"0.2 schema does not support " + " and ".join(parts)
                self.log_errors(
                    message=msg,
                    filename=os.path.basename(file_path),
                    feature_index=None,
                )
                return False

        schema_path = self.pick_schema_for_file(file_path, geojson_data)
        schema = self.load_osw_schema(schema_path)
        validator = jsonschema_rs.Draft7Validator(schema)

        # Legacy cap
        legacy_count = 0
        collected_issues: List[Dict[str, Any]] = []

        # --- STREAM over errors; STOP as soon as legacy hits the cap ---
        for err in iter_specific_errors(validator, schema, geojson_data):
            # legacy list (for backward compatibility)
            if legacy_count < max_errors:
                raw_msg = _add_additional_properties_hint(getattr(err, "message", "") or "")
                self.errors.append(f"Validation error: {raw_msg}")
                legacy_count += 1
            else:
                # We've reached the legacy cap; stop work to match original performance
                break

            # Keep every issue (no per-feature collapsing)
            fidx = _feature_index_from_error(err)
            collected_issues.append({
                "filename": filename,
                "feature_index": fidx if fidx is not None else -1,
                "error_message": [_pretty_message(err, getattr(err, 'branch_schema', schema))],
                "_kind": _err_kind(err),
            })

        # Drop noisy AnyOf summaries when specific field-level errors exist
        # for the same feature.
        has_specific_by_feature: Dict[int, bool] = {}
        for issue in collected_issues:
            fidx = issue["feature_index"]
            if issue.get("_kind") != "AnyOf":
                has_specific_by_feature[fidx] = True

        for issue in collected_issues:
            if issue.get("_kind") == "AnyOf" and has_specific_by_feature.get(issue["feature_index"], False):
                continue
            issue.pop("_kind", None)
            self.issues.append(issue)

        # Mirror original boolean behavior: False when we exactly hit the cap
        return len(self.errors) < max_errors
