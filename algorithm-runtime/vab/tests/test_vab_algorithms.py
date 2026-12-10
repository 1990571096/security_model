"""Adapter contract tests; the opt-in external check never starts training."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import algorithm_entry as adapter


BASE = {"dataset": "cifar10", "trigger_type": "SIG", "poisoned_portion": 0.1}
ABL = adapter.SUPPORTED_ALGORITHMS["vab://pre-defense/abl"]
META = adapter.SUPPORTED_ALGORITHMS["vab://pre-defense/meta-sift"]


class VabAlgorithmsTest(unittest.TestCase):
    def test_algorithm_config_keys_are_not_interchangeable(self):
        request = {"algorithm": {"configJson": json.dumps(BASE)}, "dataset": {"path": "."}}
        self.assertEqual(10, adapter.build_config(request, ABL)["tuning_epochs"])
        self.assertEqual(5, adapter.build_config(request, META)["num_sifter"])
        for spec, params in [(ABL, {"res_epochs": 3}), (META, {"tuning_epochs": 3})]:
            with self.assertRaisesRegex(adapter.IntegrationError, "unsupported"):
                adapter.build_config({**request, "customParams": json.dumps(params)}, spec)
        self.assertNotIn("vab://pre-defense/ct", adapter.SUPPORTED_ALGORITHMS)

    def test_gtsrb_rejects_a_different_file_even_with_the_same_name(self):
        with tempfile.TemporaryDirectory() as directory:
            vab = Path(directory)
            selected = vab / "selected"
            actual = vab / "dataset"
            for path in (selected, actual):
                path.mkdir()
                (path / "gtsrb_dataset.h5").write_bytes(b"test")
            config = {"dataset": "gtsrb", "data_path": str(selected)}
            with self.assertRaisesRegex(adapter.IntegrationError, "requires the same file"):
                adapter.check_local_dataset(vab, config)
            adapter.check_local_dataset(vab, {**config, "data_path": str(actual)})

    def test_cifar_rejects_a_missing_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            name, files = adapter.CIFAR_FILES["cifar10"]
            (root / name).mkdir()
            for filename in files[:-1]:
                (root / name / filename).write_bytes(b"test")
            config = {**BASE, "data_path": directory}
            with self.assertRaisesRegex(adapter.IntegrationError, files[-1]):
                adapter.check_local_dataset(root, config)
            (root / name / files[-1]).write_bytes(b"test")
            adapter.check_local_dataset(root, config)

    def test_generated_child_binds_local_loader_and_instruments_only_final_selection(self):
        with tempfile.TemporaryDirectory(prefix="vab path with spaces ") as directory:
            root = Path(directory)
            source = root / "VS Meta Sift.py"
            (root / "dataloader_data.py").write_text(
                "def load_init_data(args, download, dataset_path):\n"
                "    return download, dataset_path\n", encoding="utf-8")
            source.write_text(
                "from types import SimpleNamespace\n"
                "from dataloader_data import load_init_data\n"
                "args = SimpleNamespace()\n"
                "assert load_init_data(args, True, 'other') == (False, PLATFORM_CONFIG['data_path'])\n"
                "import os\n"
                "args.model_name, args.dataset, args.trigger_type = 'm', 'cifar10', 'SIG'\n"
                "test_log_path = os.path.join('legacy', 'out')\n"
                "new_idx = [999]\n"
                "np = None\n"
                "def platform_save_selection(path, selection, np):\n"
                "    print(os.path.basename(path), selection)\n"
                "for args.isolation_ratio in [5]:\n"
                "    new_idx = [1, 3]\n", encoding="utf-8")
            generated = adapter.make_task_script(
                source, root, root, {**BASE, "data_path": directory}, META,
                root / "progress.json", "run-test", 1)
            result = subprocess.run([sys.executable, str(generated)], check=True,
                                    capture_output=True, text=True)
            self.assertEqual("selected_indices_5.npy [1, 3]", result.stdout.strip())

    def test_purity_is_not_attributed_to_a_skipped_ratio(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "metrics.txt").write_text(
                "Current isolation_ratio: 5%\nSkipped\n"
                "Current isolation_ratio: 10%\nClean_purity: 98.50%\n", encoding="utf-8")
            purity, counts, _ = adapter.parse_metrics(root)
            self.assertEqual({"10": 98.5}, purity)
            self.assertEqual({}, counts)

    @unittest.skipUnless(os.environ.get("VAB_ADAPTER_SMOKE_ROOT"), "external VaB checkout not configured")
    def test_external_entries_compile_and_reach_argument_parser_without_training(self):
        vab = Path(os.environ["VAB_ADAPTER_SMOKE_ROOT"]).resolve()
        for key, spec in adapter.SUPPORTED_ALGORITHMS.items():
            if key.endswith("/ldd"):
                continue
            with self.subTest(algorithm=key), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                request = {
                    "algorithm": {"path": key, "configJson": json.dumps(BASE)},
                    "dataset": {"path": str(vab / "dataset")},
                }
                (root / "request.json").write_text(json.dumps(request), encoding="utf-8")
                command = [sys.executable, str(Path(adapter.__file__).resolve())]
                result_path = root / "result.json"
                result = subprocess.run(command + [
                    "--stage", "pre_defense", "--validate-only",
                    "--request", str(root / "request.json"), "--result", str(result_path),
                ], cwd=vab, env={**os.environ, "VAB_ROOT": str(vab)},
                    capture_output=True, encoding="utf-8", errors="replace", timeout=90)
                payload = json.loads(result_path.read_text(encoding="utf-8"))
                self.assertEqual(0, result.returncode, payload.get("failure_reason", result.stderr))
                generated = payload["artifacts"]["generated_script"]
                parser = subprocess.run([sys.executable, "-B", generated, "--help"], cwd=vab,
                                        capture_output=True, encoding="utf-8", errors="replace", timeout=90)
                self.assertEqual(0, parser.returncode, parser.stderr)
                self.assertIn("--data_path", parser.stdout)
