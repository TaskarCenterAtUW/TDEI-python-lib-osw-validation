import json
import os
import tempfile
import unittest
import zipfile

from src.python_osw_validation import DATASET_KEYS, OSWValidation, SCHEMA_PATH

URI = "https://sidewalks.washington.edu/opensidewalks/{}/schema.json"
EDGE = {"_id": "e1", "_u_id": "n1", "_v_id": "n2"}
ROAD = {**EDGE, "highway": "primary"}
SIDEWALK = {**EDGE, "highway": "footway", "footway": "sidewalk"}
GEOMETRIES = {
    "edges": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
    "lines": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
    "points": {"type": "Point", "coordinates": [0, 0]},
    "nodes": {"type": "Point", "coordinates": [0, 0]},
    "polygons": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
    "zones": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
}


def collection(dataset, properties, schema=URI.format("0.4")):
    data = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "geometry": GEOMETRIES[dataset], "properties": properties}
        ],
    }
    if schema is not None:
        data["$schema"] = schema
    return data


class Schema04TestCase(unittest.TestCase):
    def check(self, dataset, properties, schema=URI.format("0.4"), max_errors=20, **kwargs):
        """Schema-validate one feature and return the validator."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, f"{dataset}.geojson")
            with open(path, "w", encoding="utf-8") as file:
                json.dump(collection(dataset, properties, schema), file)
            validator = OSWValidation(zipfile_path="dummy.zip", **kwargs)
            validator.validate_osw_errors(path, max_errors=max_errors)
            return validator

    def messages(self, *args, **kwargs):
        return [
            message
            for issue in self.check(*args, **kwargs).issues
            for message in issue["error_message"]
        ]


class TestVersionSelection(Schema04TestCase):
    def test_bundled_schemas_exist_for_every_version(self):
        for version in ("0.3", "0.4"):
            for name in [f"{key}." for key in DATASET_KEYS] + [""]:
                path = os.path.join(SCHEMA_PATH, f"opensidewalks.{name}schema-{version}.json")
                with self.subTest(path=path):
                    self.assertTrue(os.path.isfile(path))

    def test_common_feature_is_valid_in_every_version(self):
        for version in ("0.2", "0.3", "0.4"):
            with self.subTest(version=version):
                self.assertEqual(self.check("edges", SIDEWALK, URI.format(version)).errors, [])

    def test_new_04_content_is_accepted_only_in_04(self):
        cases = [
            ("edges", {**EDGE, "highway": "cycleway"}),
            ("edges", {**EDGE, "highway": "track"}),
            ("edges", {**SIDEWALK, "surface": "chipseal"}),
            ("edges", {**SIDEWALK, "surface": "sand"}),
            ("edges", {**ROAD, "sidewalk:left": "separate"}),
            ("points", {"_id": "p1", "amenity": "bicycle_parking"}),
            ("points", {"_id": "p1", "man_made": "street_cabinet"}),
            ("points", {"_id": "p1", "public_transport": "platform"}),
            ("points", {"_id": "p1", "public_transport": "shelter"}),
            ("polygons", {"_id": "p1", "public_transport": "shelter"}),
        ]
        for dataset, properties in cases:
            with self.subTest(dataset=dataset, properties=properties):
                self.assertEqual(self.check(dataset, properties).errors, [])
                for version in ("0.2", "0.3"):
                    self.assertTrue(self.check(dataset, properties, URI.format(version)).errors)

    def test_02_restrictions_do_not_apply_to_04(self):
        tree = {"_id": "p1", "natural": "tree"}
        self.assertEqual(self.check("points", tree).errors, [])
        self.assertEqual(
            self.check("points", tree, URI.format("0.2")).errors,
            ["0.2 schema does not support Tree coverage"],
        )

    def test_missing_or_unknown_version_uses_04_and_fails_on_schema(self):
        cycleway = {**EDGE, "highway": "cycleway"}
        self.assertEqual(
            self.messages("edges", cycleway, None), ['"$schema" is a required property']
        )
        for schema in (URI.format("0.5"), URI.format("0.40"), "nonsense"):
            with self.subTest(schema=schema):
                messages = self.messages("edges", cycleway, schema)
                self.assertEqual(len(messages), 1)
                self.assertIn("Invalid value at '$schema'", messages[0])

    def test_overrides_win_for_every_version(self):
        for version in ("0.2", "0.3", "0.4"):
            data = {"$schema": URI.format(version)}
            with self.subTest(version=version):
                v = OSWValidation("dummy.zip", schema_paths={"nodes": "n.json", "edges": "e.json"})
                self.assertEqual(v.pick_schema_for_file("a.nodes.geojson", data), "n.json")
                self.assertEqual(v.pick_schema_for_file("unknown.json", data), "e.json")
                self.assertIn("points.schema", v.pick_schema_for_file("points.geojson", data))
                v = OSWValidation("dummy.zip", line_schema_path="line.json")
                self.assertEqual(v.pick_schema_for_file("unknown.json", data), "line.json")
                v = OSWValidation("dummy.zip", schema_file_path="all.json")
                self.assertEqual(v.pick_schema_for_file("a.nodes.geojson", data), "all.json")

    def validate_versions(self, versions, **kwargs):
        """Validate a ZIP of matching nodes, edges and points; `versions` maps dataset to `$schema`."""
        node = {"type": "Feature", "geometry": GEOMETRIES["nodes"], "properties": {"_id": "n1"}}
        end = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [1, 1]}, "properties": {"_id": "n2"}}
        files = {
            "nodes": {**collection("nodes", {}, versions["nodes"]), "features": [node, end]},
            "edges": collection("edges", SIDEWALK, versions["edges"]),
            "points": collection("points", {"_id": "p1", "amenity": "bench"}, versions["points"]),
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "dataset.zip")
            with zipfile.ZipFile(path, "w") as archive:
                for dataset, data in files.items():
                    archive.writestr(f"x.{dataset}.geojson", json.dumps(data))
            return OSWValidation(zipfile_path=path, **kwargs).validate()

    def test_one_version_across_files_is_accepted(self):
        for version in ("0.2", "0.3", "0.4"):
            with self.subTest(version=version):
                result = self.validate_versions(dict.fromkeys(("nodes", "edges", "points"), URI.format(version)))
                self.assertTrue(result.is_valid, result.errors)

    def test_02_and_03_can_be_mixed(self):
        for one, other in (("0.2", "0.3"), ("0.3", "0.2")):
            with self.subTest(one=one, other=other):
                result = self.validate_versions(
                    {"nodes": URI.format(one), "edges": URI.format(other), "points": URI.format(one)}
                )
                self.assertTrue(result.is_valid, result.errors)

    def test_04_mixed_with_02_and_03_is_rejected(self):
        result = self.validate_versions(
            {"nodes": URI.format("0.2"), "edges": URI.format("0.3"), "points": URI.format("0.4")}
        )
        self.assertFalse(result.is_valid)
        self.assertIn(
            "Found 0.2 in x.nodes.geojson; 0.3 in x.edges.geojson; 0.4 in x.points.geojson.", result.errors[0]
        )

    def test_04_mixed_with_an_earlier_version_is_rejected(self):
        for old, new in (("0.2", "0.4"), ("0.3", "0.4"), ("0.4", "0.3")):
            with self.subTest(old=old, new=new):
                result = self.validate_versions(
                    {"nodes": URI.format(old), "edges": URI.format(new), "points": URI.format(old)}
                )
                self.assertFalse(result.is_valid)
                found = "; ".join(sorted([
                    f"{old} in x.nodes.geojson, x.points.geojson", f"{new} in x.edges.geojson",
                ]))
                self.assertEqual(result.errors, [
                    "All files in a dataset must use the same OSW schema. 0.4 files cannot be mixed "
                    f"with 0.2 or 0.3 files. Found {found}. Update '$schema' so they match and retry again."
                ])
                self.assertEqual(result.issues[0]["filename"], "dataset.zip")

    def test_overridden_files_are_not_compared(self):
        nodes_04 = os.path.join(SCHEMA_PATH, "opensidewalks.nodes.schema-0.4.json")
        result = self.validate_versions(
            {"nodes": URI.format("0.3"), "edges": URI.format("0.4"), "points": URI.format("0.4")},
            schema_paths={"nodes": nodes_04},
        )
        self.assertTrue(result.is_valid, result.errors)

        # The files without an override still have to match each other
        result = self.validate_versions(
            {"nodes": URI.format("0.3"), "edges": URI.format("0.4"), "points": URI.format("0.3")},
            schema_paths={"nodes": nodes_04},
        )
        self.assertFalse(result.is_valid)
        self.assertIn("Found 0.3 in x.points.geojson; 0.4 in x.edges.geojson.", result.errors[0])

    def test_single_schema_override_skips_the_comparison(self):
        result = self.validate_versions(
            {"nodes": URI.format("0.3"), "edges": URI.format("0.4"), "points": URI.format("0.4")},
            schema_file_path=os.path.join(SCHEMA_PATH, "opensidewalks.schema-0.4.json"),
        )
        self.assertNotIn("cannot be mixed", " ".join(result.errors or []))

    def test_unknown_version_beside_a_known_one_is_a_schema_error(self):
        for schema in (None, URI.format("0.5")):
            with self.subTest(schema=schema):
                result = self.validate_versions(
                    {"nodes": URI.format("0.3"), "edges": schema, "points": URI.format("0.3")}
                )
                self.assertFalse(result.is_valid)
                self.assertNotIn("cannot be mixed", result.errors[0])
                self.assertIn("schema", result.errors[0])

    def test_empty_file_is_reported_clearly(self):
        for version in ("0.3", "0.4"):
            for dataset in DATASET_KEYS:
                with self.subTest(version=version, dataset=dataset), tempfile.TemporaryDirectory() as tmpdir:
                    path = os.path.join(tmpdir, "x.zip")
                    with zipfile.ZipFile(path, "w") as archive:
                        archive.writestr(f"x.{dataset}.geojson", json.dumps({
                            "type": "FeatureCollection", "$schema": URI.format(version), "features": [],
                        }))
                    result = OSWValidation(zipfile_path=path).validate()
                    self.assertFalse(result.is_valid)
                    self.assertIn("[] has less than 1 item", result.errors[0])

    def test_local_schema_patches_hold(self):
        self.assertEqual(self.check("edges", {**SIDEWALK, "length": 6629.35}).errors, [])
        self.assertTrue(
            self.check("points", {"_id": "p1", "natural": "tree", "leaf_type": "mixed"}).errors
        )


class TestErrorMessages(Schema04TestCase):
    def assert_messages(self, dataset, properties, *fragments):
        messages = self.messages(dataset, properties)
        self.assertEqual(len(messages), len(fragments), messages)
        for message, fragment in zip(messages, fragments):
            self.assertIn(fragment, message)
            self.assertNotIn("not valid under any", message)

    def test_bad_field_value(self):
        self.assert_messages("edges", {**SIDEWALK, "surface": "lava"}, "Invalid value at 'surface': 'lava'")
        self.assert_messages("edges", {**ROAD, "sidewalk:left": "yes"}, "no|separate|unknown")
        self.assert_messages("edges", {**ROAD, "width": "unknown"}, "Acceptable datatype is number")
        self.assert_messages("edges", {**ROAD, "width": -1}, "-1 is less than the minimum of 0")

    def test_number_or_unknown_fields(self):
        for value in (0.02, "unknown"):
            self.assertEqual(self.check("edges", {**ROAD, "bike_lane:left:incline": value}).errors, [])
        self.assert_messages(
            "edges", {**ROAD, "bike_lane:left:incline": "steep"},
            "Invalid value at 'bike_lane:left:incline': 'steep'. Acceptable values are unknown or a number,",
        )
        self.assert_messages(
            "edges", {**ROAD, "bike_lane:left:incline": 7}, "7 is greater than the maximum of 1"
        )

    def test_invalid_roadside_values(self):
        cases = [
            # Unsided keys are not part of the schema
            ("bike_lane", "yes", "change it to ext:bike_lane"),
            ("bike_lane:left:width", 600, "600 is greater than the maximum of 500"),
            ("paved_shoulder:left:cross_slope", 1.5, "1.5 is greater than the maximum of 1"),
            ("bike_lane:left:separation", "barrier", "Invalid value at 'bike_lane:left:separation': 'barrier'"),
        ]
        for key, value, fragment in cases:
            with self.subTest(key=key, value=value):
                self.assert_messages("edges", {**ROAD, key: value}, fragment)

    def test_unknown_roadside_key(self):
        self.assert_messages("edges", {**ROAD, "verge:left": "yes"}, "change it to ext:verge:left")

    def test_bad_type_tag_lists_values_from_all_types(self):
        self.assert_messages("edges", {**EDGE, "highway": "bogus"}, "and 8 more")
        self.assert_messages(
            "edges", {**EDGE, "highway": "footway", "footway": "bogus"},
            "crossing|sidewalk|traffic_island",
        )
        self.assert_messages(
            "points", {"_id": "p1", "amenity": "bogus"}, "bench|waste_basket|bicycle_parking"
        )

    def test_missing_type_tag(self):
        self.assert_messages("edges", {**EDGE, "surface": "asphalt"}, '"highway" is a required property')
        self.assert_messages(
            "edges", {**EDGE, "footway": "crossing", "crossing": "marked", "length": 10.4},
            "'crossing' was unexpected",
            '"highway" is a required property',
        )

    def test_missing_ids(self):
        self.assert_messages("edges", {"_id": "e1", "highway": "primary"}, '"_u_id"', '"_v_id"')

    def test_unknown_key_on_custom_feature(self):
        self.assert_messages("edges", {**EDGE, "foo": "x"}, "change it to ext:foo")

    def test_malformed_properties(self):
        for properties in (None, [], "text"):
            with self.subTest(properties=properties):
                validator = self.check("points", properties)
                self.assertEqual(len(validator.errors), 1)
                self.assertIn("object", validator.errors[0])

    def test_legacy_errors_match_issues_and_respect_cap(self):
        validator = self.check("edges", {"highway": "primary"}, max_errors=2)
        self.assertEqual(
            validator.errors,
            ['Validation error: "_id" is a required property',
             'Validation error: "_u_id" is a required property'],
        )
        self.assertEqual([issue["feature_index"] for issue in validator.issues], [0, 0])


class TestEndToEnd(unittest.TestCase):
    def test_04_zip_is_valid(self):
        nodes = collection("nodes", {"_id": "n1"})
        nodes["features"].append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [1, 1]},
            "properties": {"_id": "n2"},
        })
        edges = collection("edges", {**ROAD, "sidewalk:left": "separate"})
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "osw.zip")
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("a.nodes.geojson", json.dumps(nodes))
                archive.writestr("a.edges.geojson", json.dumps(edges))
            result = OSWValidation(zipfile_path=path).validate()
        self.assertTrue(result.is_valid, result.errors)


if __name__ == "__main__":
    unittest.main()
