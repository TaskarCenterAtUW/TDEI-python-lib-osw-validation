"""End-to-end checks of the OSW 0.4 datasets in tests/assets."""
import json
import os
import unittest
import zipfile

from src.python_osw_validation import OSWValidation

ASSETS_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")


class TestSchema04Datasets(unittest.TestCase):
    def validate(self, name):
        return OSWValidation(zipfile_path=os.path.join(ASSETS_PATH, name)).validate()

    def assert_issues(self, name, expected):
        """Check that `name` fails with exactly `expected`: (dataset, feature index, message part)."""
        result = self.validate(name)
        self.assertFalse(result.is_valid)
        found = {
            (issue["filename"].split(".")[-2], issue["feature_index"]): issue["error_message"]
            for issue in result.issues
        }
        self.assertEqual(set(found), {(dataset, index) for dataset, index, _ in expected})
        self.assertEqual(len(result.issues), len(expected))
        for dataset, index, fragment in expected:
            with self.subTest(dataset=dataset, feature_index=index):
                self.assertEqual(len(found[dataset, index]), 1)
                self.assertIn(fragment, found[dataset, index][0])

    def test_valid_dataset_with_all_files_and_new_types(self):
        result = self.validate("osw_0.4_valid.zip")
        self.assertTrue(result.is_valid, result.errors)

    def test_valid_dataset_covers_the_new_content(self):
        """Guard the fixture itself, so the test above keeps meaning something."""
        properties = {}
        with zipfile.ZipFile(os.path.join(ASSETS_PATH, "osw_0.4_valid.zip")) as archive:
            for name in archive.namelist():
                data = json.loads(archive.read(name))
                self.assertTrue(data["$schema"].endswith("/0.4/schema.json"))
                properties[name.split(".")[-2]] = [feature["properties"] for feature in data["features"]]
        self.assertEqual(set(properties), {"edges", "lines", "nodes", "points", "polygons", "zones"})

        roads = [edge for edge in properties["edges"] if "roadside:left" in edge]
        self.assertEqual({edge["highway"] for edge in roads}, {
            "primary", "secondary", "tertiary", "residential", "service", "trunk",
            "unclassified", "track", "living_street", "pedestrian",
        })
        self.assertIn("cycleway", {edge["highway"] for edge in properties["edges"]})
        for feature in ("bike_lane", "paved_shoulder", "unpaved_shoulder", "sideslope"):
            for side in ("left", "right"):
                for suffix in ("", ":surface", ":width", ":incline", ":cross_slope", ":separation"):
                    self.assertIn(f"{feature}:{side}{suffix}", roads[0])

    def test_campus_dataset_is_valid(self):
        result = self.validate("osw_0.4_campus_valid.zip")
        self.assertTrue(result.is_valid, result.errors)

    def test_invalid_roadside_values(self):
        self.assert_issues("osw_0.4_invalid_roadside.zip", [
            ("edges", 0, "Invalid value at 'sidewalk:left': 'yes'"),
            ("edges", 1, "change it to ext:bike_lane"),
            ("edges", 2, "600 is greater than the maximum of 500"),
            ("edges", 3, "1.5 is greater than the maximum of 1"),
            ("edges", 4, "Invalid value at 'bike_lane:left:separation': 'barrier'"),
            ("edges", 5, "Invalid value at 'sideslope:right:incline': 'steep'"),
            ("edges", 6, "Invalid value at 'roadside:left': 'maybe'"),
            ("edges", 7, "Invalid value at 'unpaved_shoulder:right:surface': 'lava'"),
        ])

    def test_invalid_types(self):
        self.assert_issues("osw_0.4_invalid_types.zip", [
            ("edges", 0, "change it to ext:bike_lane:left"),  # roadside field on a cycleway
            ("edges", 1, "change it to ext:roadside:left"),  # roadside field on a sidewalk
            ("edges", 2, "Invalid value at 'highway': 'bogus'"),
            ("points", 0, "Invalid value at 'amenity': 'shelter'"),
            ("points", 1, "Invalid value at 'public_transport': 'station'"),
            ("polygons", 0, "Invalid value at 'public_transport': 'platform'"),
        ])

    def test_edge_pointing_to_a_missing_node(self):
        result = self.validate("osw_0.4_missing_node.zip")
        self.assertFalse(result.is_valid)
        self.assertEqual(len(result.errors), 1)
        self.assertIn("unmatched _v_id's: missing", result.errors[0])

    def test_04_content_in_a_03_dataset(self):
        self.assert_issues("osw_0.3_with_0.4_content.zip", [
            ("edges", 0, "Invalid value at 'highway': 'cycleway'"),
            ("edges", 1, "change it to ext:bike_lane:left"),
            ("edges", 2, "Invalid value at 'surface': 'chipseal'"),
        ])

    def test_mixed_03_and_04_files(self):
        result = self.validate("osw_mixed_0.3_0.4.zip")
        self.assertFalse(result.is_valid)
        self.assertEqual(len(result.errors), 1)
        self.assertIn(
            "Found 0.3 in wa.sample.nodes.geojson, wa.sample.points.geojson; 0.4 in wa.sample.edges.geojson.",
            result.errors[0],
        )


if __name__ == "__main__":
    unittest.main()
