import json
import re
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional

import geopandas as gpd
import jsonschema_rs


def _coordinate_values_exceed_decimal_places(values: Any, max_decimal_places: int) -> bool:
    if isinstance(values, Decimal):
        return values.is_finite() and max(0, -values.as_tuple().exponent) > max_decimal_places
    if isinstance(values, list):
        return any(_coordinate_values_exceed_decimal_places(value, max_decimal_places) for value in values)
    return False


def _geometry_exceeds_coordinate_precision(geometry: Any, max_decimal_places: int) -> bool:
    if not isinstance(geometry, dict):
        return False
    if _coordinate_values_exceed_decimal_places(geometry.get("coordinates"), max_decimal_places):
        return True
    geometries = geometry.get("geometries", [])
    if not isinstance(geometries, list):
        return False
    return any(
        _geometry_exceeds_coordinate_precision(child, max_decimal_places)
        for child in geometries
    )


def _geojson_features_exceeding_coordinate_precision(
    file_path: str, max_decimal_places: int = 7
) -> List[Optional[int]]:
    """Return feature indices whose coordinates exceed the decimal-place limit.

    A single-`Feature` or bare-geometry document has no feature index, so it is
    reported as `None` when it violates the limit.
    """
    with open(file_path, 'r', encoding='utf-8') as file:
        data = json.load(file, parse_float=Decimal)

    if not isinstance(data, dict):
        return []
    if data.get("type") == "FeatureCollection":
        features = data.get("features", [])
        if not isinstance(features, list):
            return []
        return [
            index
            for index, feature in enumerate(features)
            if isinstance(feature, dict)
            and _geometry_exceeds_coordinate_precision(feature.get("geometry"), max_decimal_places)
        ]
    if data.get("type") == "Feature":
        geometry = data.get("geometry")
    else:
        geometry = data
    return [None] if _geometry_exceeds_coordinate_precision(geometry, max_decimal_places) else []


def _geojson_file_has_excess_coordinate_precision(file_path: str, max_decimal_places: int = 7) -> bool:
    """Return whether serialized GeoJSON coordinates exceed the decimal-place limit."""
    return bool(_geojson_features_exceeding_coordinate_precision(file_path, max_decimal_places))


def _read_geojson_without_ext(file_path: str) -> gpd.GeoDataFrame:
    """Load a GeoJSON file into a GeoDataFrame with ext:* properties removed.

    Why: pyogrio/GDAL infers a single dtype per property column when reading
    GeoJSON. Extension tags (ext:*) are free-form by spec and may legitimately
    mix numbers and strings across features, which breaks that inference and
    surfaces as a confusing JSON parse error. Schema validation has already
    accepted these properties; the GeoDataFrame is only used for geometry and
    _id-based integrity checks, so dropping ext:* here is safe.
    """
    with open(file_path, 'r') as f:
        data = json.load(f)
    for feature in data.get('features', []):
        props = feature.get('properties')
        if isinstance(props, dict):
            for key in [k for k in props if isinstance(k, str) and k.startswith('ext:')]:
                del props[key]
    crs = (data.get('crs') or {}).get('properties', {}).get('name')
    return gpd.GeoDataFrame.from_features(data.get('features', []), crs=crs)

_ADDITIONAL_PROPERTIES_RE = re.compile(
    r"Additional properties are not allowed \('(?P<tag>[^']+)' was unexpected\)"
)
_ENUM_RE = re.compile(r'^(?P<got>.+?) is not one of (?P<allowed>.+)$')
_TYPE_RE = re.compile(r'^(?P<got>.+?) is not of type (?P<type>.+)$')


def _add_additional_properties_hint(msg: str) -> str:
    match = _ADDITIONAL_PROPERTIES_RE.search(msg)
    if not match:
        return msg
    tag = match.group("tag")
    return f"{msg}. If you want to carry this tag, change it to ext:{tag}"

def _feature_index_from_error(err) -> Optional[int]:
    """
    Return the index after 'features' in the instance path, else None.
    Works with jsonschema_rs errors.
    """
    path = list(getattr(err, "instance_path", []))
    for i, seg in enumerate(path):
        if seg == "features" and i + 1 < len(path) and isinstance(path[i + 1], int):
            return path[i + 1]
    return None

def _err_kind(err) -> str:
    """
    Best-effort classification of error kind.
    Prefers jsonschema_rs 'kind', falls back to 'validator', then message.
    """
    kobj = getattr(err, "kind", None)
    if kobj is not None:
        return type(kobj).__name__.split("_")[-1]  # e.g. 'AnyOf', 'Enum', 'Required'
    v = getattr(err, "validator", None)
    if isinstance(v, str):
        return v[0].upper() + v[1:]  # 'anyOf' -> 'AnyOf'
    msg = getattr(err, "message", "") or ""
    return "AnyOf" if "anyOf" in msg else ""


def _clean_enum_message(err) -> str:
    """Compact enum error (strip ‘…or N other candidates’)."""
    msg = getattr(err, "message", "") or ""
    msg = re.sub(r"\s*or\s+\d+\s+other candidates", "", msg)
    return msg.split("\n")[0]

def _friendly_enum_message(err, schema=None) -> str:
    raw = _clean_enum_message(err)
    match = _ENUM_RE.match(raw)
    if not match:
        return raw

    path = list(getattr(err, "instance_path", []) or [])
    field = path[-1] if path and isinstance(path[-1], str) else "value"
    got = match.group("got").strip('"')
    allowed = match.group("allowed")
    values = []
    if schema is not None:
        try:
            node = schema
            for seg in list(getattr(err, "schema_path", []) or []):
                node = node[seg]
            if isinstance(node, list):
                values = [str(v) for v in node]
            elif isinstance(node, dict) and isinstance(node.get("enum"), list):
                values = [str(v) for v in node["enum"]]
        except Exception:
            values = []
    if not values:
        values = re.findall(r'"([^"]+)"', allowed)
    if values:
        shown = values[:5]
        allowed_text = "|".join(shown)
        if len(values) > 5:
            allowed_text = f"{allowed_text}| and {len(values) - 5} more"
    else:
        allowed_text = allowed
    return (
        f"Invalid value at '{field}': '{got}'. "
        f"Acceptable values can be one of {allowed_text}, provide a valid value and retry again."
    )

def _friendly_type_message(err, schema) -> Optional[str]:
    raw = (getattr(err, "message", "") or "").split("\n")[0]
    if not _TYPE_RE.match(raw):
        return None

    path = list(getattr(err, "instance_path", []) or [])
    field = path[-1] if path and isinstance(path[-1], str) else "value"
    type_match = _TYPE_RE.match(raw)
    got = type_match.group("got")
    expected_type = type_match.group("type").strip('"')

    try:
        node = schema
        for seg in list(getattr(err, "schema_path", []) or []):
            node = node[seg]

        parent = None
        schema_path = list(getattr(err, "schema_path", []) or [])
        if schema_path:
            parent = schema
            for seg in schema_path[:-1]:
                parent = parent[seg]

        if isinstance(parent, dict) and isinstance(parent.get("enum"), list):
            enum_values = list(parent["enum"])
            shown = enum_values[:5]
            allowed = "|".join(str(v) for v in shown)
            if len(enum_values) > 5:
                allowed = f"{allowed}| and {len(enum_values) - 5} more"
            cleaned_got = got.strip('"')
            return (
                f"Invalid value at '{field}': '{cleaned_got}'. "
                f"Acceptable values can be one of {allowed}, provide a valid value and retry again."
            )
    except Exception:
        pass

    cleaned_got = got.strip('"')
    return (
        f"Invalid value at '{field}': '{cleaned_got}' . "
        f"Acceptable datatype is {expected_type} ; provide a valid value and retry"
    )

def _has_enum_context(err, schema) -> bool:
    """True when this error is an enum mismatch or type mismatch on an enum-constrained field."""
    if _err_kind(err) == "Enum":
        return True
    if _err_kind(err) != "Type":
        return False
    return _friendly_type_message(err, schema) is not None


def _instance_path_str(err) -> str:
    """Render jsonschema instance path as a readable JSON path."""
    path = list(getattr(err, "instance_path", []) or [])
    if not path:
        return ""

    parts = []
    for seg in path:
        if isinstance(seg, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{seg}]"
            else:
                parts.append(f"[{seg}]")
        else:
            parts.append(str(seg))
    return ".".join(parts)


def _with_path(err, msg: str) -> str:
    path = _instance_path_str(err)
    if not path:
        return msg
    return f"{msg} (at: {path})"


def _describe_accepted_values(branches: Any) -> Optional[str]:
    """Describe a field-level union of numbers and constants: `unknown or a number`."""
    if not isinstance(branches, list):
        return None
    parts = []
    for branch in branches:
        if isinstance(branch, dict) and "const" in branch:
            parts.append(str(branch["const"]))
        elif isinstance(branch, dict) and branch.get("type") == "number":
            parts.append("a number")
        else:
            return None
    return " or ".join(parts) or None


def _pretty_message(err, schema) -> str:
    """
    Convert a jsonschema_rs error to a concise, user-friendly string.

    Special handling:
      - Enum  → compact message
      - AnyOf → summarize the union of 'required' fields across branches:
                "must include one of: <fields>"
    """
    kind = _err_kind(err)

    if kind == "Enum":
        return _add_additional_properties_hint(_friendly_enum_message(err, schema))

    if kind == "Type":
        friendly_type = _friendly_type_message(err, schema)
        if friendly_type:
            return _add_additional_properties_hint(friendly_type)

    if kind == "AnyOf":
        # Follow schema_path to the anyOf node; union of 'required' keys in branches.
        sub = schema
        try:
            for seg in getattr(err, "schema_path", []):
                sub = sub[seg]

            required = set()

            def crawl(node):
                if isinstance(node, dict):
                    if isinstance(node.get("required"), list):
                        required.update(node["required"])
                    for key in ("allOf", "anyOf", "oneOf"):
                        if isinstance(node.get(key), list):
                            for child in node[key]:
                                crawl(child)
                elif isinstance(node, list):
                    for child in node:
                        crawl(child)

            crawl(sub)

            accepted = _describe_accepted_values(sub)
            if accepted and not required:
                path = list(getattr(err, "instance_path", []) or [])
                field = path[-1] if path and isinstance(path[-1], str) else "value"
                got = (getattr(err, "message", "") or "").split(" is not valid under any", 1)[0].strip('"')
                return (
                    f"Invalid value at '{field}': '{got}'. "
                    f"Acceptable values are {accepted}, provide a valid value and retry again."
                )

            if required:
                props = ", ".join(sorted(required))
                return _with_path(err, _add_additional_properties_hint(f"must include one of: {props}"))
        except Exception:
            pass

    # Default: first line from library message
    friendly_enum = _friendly_enum_message(err, schema)
    if friendly_enum != _clean_enum_message(err):
        return _add_additional_properties_hint(friendly_enum)

    friendly_type = _friendly_type_message(err, schema)
    if friendly_type:
        return _add_additional_properties_hint(friendly_type)

    default_msg = (getattr(err, "message", "") or "").split("\n")[0]
    return _with_path(err, _add_additional_properties_hint(default_msg))


def _rank_for(err) -> tuple:
    """
    Ranking for 'best' error per feature.
    Prefer Type/Required/Const > Enum > (Pattern/Minimum/Maximum) > others.
    """
    kind = _err_kind(err)
    order = (
        0 if kind in {"Type", "Required", "Const"} else
        1 if kind == "Enum" else
        2 if kind in {"Pattern", "Minimum", "Maximum"} else
        3
    )
    length = len(getattr(err, "message", "") or "")
    return (order, length)


def _inline_refs(node: Any, definitions: Dict[str, Any], seen: tuple = ()) -> Any:
    """Return `node` with local `#/definitions/...` references expanded."""
    if isinstance(node, list):
        return [_inline_refs(child, definitions, seen) for child in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str):
        name = ref.rsplit("/", 1)[-1]
        if name in seen or name not in definitions:
            return {}  # recursive or external: accept anything, this is only used to explain errors
        return _inline_refs(definitions[name], definitions, seen + (name,))
    return {key: _inline_refs(child, definitions, seen) for key, child in node.items()}


class _FeatureType:
    """One `anyOf` branch of a schema, e.g. Sidewalk, and the tags that identify it."""

    def __init__(self, schema: Dict[str, Any]):
        self.schema = schema
        fields = schema.get("properties", {}).get("properties", {})
        self.properties = fields.get("properties", {})
        # Required enum fields identify the type: highway=footway + footway=sidewalk
        self.tags = {
            key: self.properties[key]["enum"]
            for key in fields.get("required", [])
            if isinstance(self.properties.get(key, {}).get("enum"), list)
        }

    def failing_tags(self, props: Dict[str, Any]) -> List[str]:
        return [key for key, allowed in self.tags.items() if props.get(key) not in allowed]

    def with_tag_values(self, tag: str, values: List[Any]) -> "_FeatureType":
        """Copy of this type whose `tag` accepts (and so reports) all of `values`."""
        fields = self.schema["properties"]["properties"]
        properties = {**self.properties, tag: {**self.properties[tag], "enum": values}}
        return _FeatureType({
            **self.schema,
            "properties": {
                **self.schema["properties"],
                "properties": {**fields, "properties": properties},
            },
        })

    def errors(self, feature: Any) -> list:
        return list(jsonschema_rs.Draft7Validator(self.schema).iter_errors(feature))


def _candidate_types(feature: Any, types: List[_FeatureType]) -> List[_FeatureType]:
    """Return the feature types the author most plausibly meant."""
    props = feature.get("properties") if isinstance(feature, dict) else None
    if not isinstance(props, dict):
        return types[:1]

    failing = [(feature_type, feature_type.failing_tags(props)) for feature_type in types]
    matches = [feature_type for feature_type, tags in failing if not tags]
    best = max(matches, key=lambda feature_type: len(feature_type.tags), default=None)
    best_tag_count = len(best.tags) if best else 0
    best_properties = best.properties if best else {}

    # One tag away from a more specific type
    near = [
        (feature_type, tags[0]) for feature_type, tags in failing
        if len(tags) == 1 and len(feature_type.tags) > best_tag_count
    ]

    # ...because its value is wrong: footway=bogus, highway=bogus
    misvalued = [(t, tag) for t, tag in near if tag in props and tag not in best_properties]
    if misvalued:
        accepted: Dict[str, List[Any]] = {}
        for feature_type, tag in misvalued:
            values = accepted.setdefault(tag, [])
            values.extend(v for v in feature_type.tags[tag] if v not in values)
        return [t.with_tag_values(tag, accepted[tag]) for t, tag in misvalued]

    # ...or because it is absent: surface without highway. Keep the types that
    # account for most of the properties an untagged feature may not carry.
    if best_tag_count == 0:
        unexpected = {k for k in props if not k.startswith("ext:") and k not in best_properties}
        absent = [(t, len(unexpected & set(t.properties))) for t, tag in near if tag not in props]
        most_explained = max((count for _, count in absent), default=0)
        if most_explained:
            return [t for t, count in absent if count == most_explained]

    return [best] if best else types


def iter_specific_errors(validator, schema: Dict[str, Any], data: Any) -> Iterator[Any]:
    """Yield schema errors, replacing opaque feature-level `anyOf` failures.

    OSW 0.4 schemas describe a feature as `anyOf` a list of `$ref`ed types, so any
    mistake is reported only as "<entire feature> is not valid under any of the
    schemas". Work out which type was meant and yield that type's own errors.
    """
    types: Optional[List[_FeatureType]] = None
    for err in validator.iter_errors(data):
        path = list(getattr(err, "instance_path", None) or [])
        if not (_err_kind(err) == "AnyOf" and len(path) == 2 and path[0] == "features"):
            yield err
            continue

        if types is None:
            items = schema.get("properties", {}).get("features", {}).get("items", {})
            branches = items.get("anyOf", []) if isinstance(items, dict) else []
            types = [
                _FeatureType(_inline_refs(branch, schema.get("definitions", {})))
                for branch in branches
            ]
        feature = data["features"][path[1]]
        attempts = [(t, t.errors(feature)) for t in _candidate_types(feature, types)]
        feature_type, errors = min(attempts, key=lambda attempt: len(attempt[1]), default=(None, []))
        if not errors:
            yield err  # never let a rejected feature pass because it could not be explained
            continue

        for nested in errors:
            yield SimpleNamespace(
                message=nested.message,
                kind=nested.kind,
                instance_path=path + list(nested.instance_path),
                schema_path=list(nested.schema_path),
                branch_schema=feature_type.schema,
            )
