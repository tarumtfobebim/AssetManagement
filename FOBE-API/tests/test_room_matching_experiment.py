"""Isolated evidence-ranking tests; no runtime mapping rules are changed."""
import importlib.util
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory

spec = importlib.util.spec_from_file_location('room_matching_experiment', Path(__file__).resolve().parents[2] / 'scripts' / 'room_matching_experiment.py')
experiment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(experiment)


class RoomMatchingExperimentTests(unittest.TestCase):
    def test_components_ignore_order_case_and_hyphens(self):
        groups, missing = experiment.location_groups(['Level 2, NORTH-Suite', 'north suite, level 2', None])
        self.assertEqual((len(groups), missing), (1, 1))
        self.assertEqual(next(iter(groups.values()))['count'], 2)
        self.assertTrue(experiment.compare(['North-Suite'], groups)['North-Suite'][0]['exact'])

    def test_shared_keyword_is_only_partial_evidence(self):
        groups, _ = experiment.location_groups(['Red Area, Level 1'])
        result = experiment.compare(['Red-Room', 'Blue-Room'], groups)['Red-Room'][0]
        self.assertEqual(result['classification'], 'partial')
        self.assertFalse(result['exact'])

    def test_conflicting_exact_models_are_ambiguous(self):
        groups, _ = experiment.location_groups(['North Room, South Room'])
        result = experiment.compare(['North Room', 'South Room'], groups)
        self.assertEqual(result['North Room'][0]['classification'], 'ambiguous')
        self.assertEqual(result['South Room'][0]['classification'], 'ambiguous')

    def test_generic_overlap_does_not_imply_exact(self):
        groups, _ = experiment.location_groups(['West Room Annex'])
        results = experiment.compare(['East Room', 'North Room'], groups)
        self.assertTrue(all(results[key][0]['classification'] == 'weak' for key in results))

    def test_discovery_preserves_filename(self):
        with TemporaryDirectory() as directory:
            (Path(directory) / 'My Room.IFC').touch()
            (Path(directory) / 'ignore.txt').touch()
            self.assertEqual(experiment.discover_models(directory), ['My Room'])

    def test_different_codes_are_not_substring_matches(self):
        groups, _ = experiment.location_groups(['A101C'])
        result = experiment.compare(['A101'], groups)['A101'][0]
        self.assertFalse(result['exact'])
        self.assertEqual(result['classification'], 'unmatched')

    def test_model_normalization_collision_is_rejected(self):
        with self.assertRaises(ValueError):
            experiment.compare(['North-Room', 'north room'], {})


if __name__ == '__main__':
    unittest.main()
