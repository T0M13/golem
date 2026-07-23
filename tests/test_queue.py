import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import server
from app.comfy_client import ComfyError


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.originals = {
            "QUEUE_ROOT": server.QUEUE_ROOT,
            "QUEUE_INPUTS": server.QUEUE_INPUTS,
            "QUEUE_FILE": server.QUEUE_FILE,
            "INBOX": server.INBOX,
            "COLLECTIONS": server.COLLECTIONS,
            "QUEUE": server.QUEUE,
        }
        server.QUEUE_ROOT = root / "queue"
        server.QUEUE_INPUTS = server.QUEUE_ROOT / "inputs"
        server.QUEUE_FILE = server.QUEUE_ROOT / "state.json"
        server.INBOX = root / "inbox"
        server.COLLECTIONS = root / "collections"
        for folder in (server.QUEUE_ROOT, server.QUEUE_INPUTS,
                       server.INBOX, server.COLLECTIONS):
            folder.mkdir(parents=True, exist_ok=True)
        server.QUEUE = server._default_queue()

    def tearDown(self):
        for name, value in self.originals.items():
            setattr(server, name, value)
        self.temp.cleanup()

    def options(self, **updates):
        options = server._generation_options({})
        options.update(updates)
        return options

    def add_item(self, name="Apple", **updates):
        return server._add_queue_image(
            name,
            "low-poly fruit",
            b"fake-png",
            "image/png",
            self.options(**updates),
        )

    def test_add_is_persistent_and_public(self):
        item = self.add_item()

        self.assertTrue(Path(item["source"]).is_file())
        saved = json.loads(server.QUEUE_FILE.read_text(encoding="utf-8"))
        self.assertEqual(saved["items"][0]["name"], "Apple")

        public = server._queue_public()
        self.assertEqual(public["counts"]["pending"], 1)
        self.assertEqual(public["items"][0]["source_url"],
                         f"/api/queue/source/{item['id']}")
        self.assertNotIn("source", public["items"][0])

    def test_inbox_scan_imports_image_and_sidecar_description(self):
        (server.INBOX / "Red_Apple.png").write_bytes(b"fake-png")
        (server.INBOX / "Red_Apple.txt").write_text(
            "A clean red apple reference", encoding="utf-8"
        )

        added = server._scan_inbox(self.options())

        self.assertEqual(added, 1)
        self.assertFalse((server.INBOX / "Red_Apple.png").exists())
        self.assertEqual(server.QUEUE["items"][0]["description"],
                         "A clean red apple reference")

    def test_finished_output_is_copied_to_collection(self):
        item = self.add_item()
        generated = Path(self.temp.name) / "generated.glb"
        generated.write_bytes(b"glb-data")
        job = {
            "downloads": [{"label": "Textured GLB", "path": str(generated),
                           "name": "generated.glb"}],
            "preview_file": str(generated),
            "stats": {"triangles": 1500},
        }

        server._copy_queue_outputs(item, job)

        target = Path(item["output_dir"])
        self.assertEqual((target / "apple.glb").read_bytes(), b"glb-data")
        self.assertTrue((target / "source.png").is_file())
        self.assertTrue((target / "metadata.json").is_file())
        self.assertEqual(Path(item["preview_file"]).name, "apple.glb")

    def test_failure_retries_once_then_stops(self):
        item = self.add_item(max_retries=1)
        with mock.patch.object(
            server, "_start_generation", side_effect=ComfyError("GPU failed")
        ):
            server._run_queue_item(item)
            self.assertEqual(item["status"], "pending")
            self.assertEqual(item["attempts"], 1)
            server._run_queue_item(item)

        self.assertEqual(item["status"], "failed")
        self.assertEqual(item["attempts"], 2)
        self.assertIn("GPU failed", item["error"])

    def test_interrupted_state_returns_to_pending_on_load(self):
        server.QUEUE_FILE.write_text(json.dumps({
            "running": True,
            "collection": "Fruit Collection",
            "items": [{"id": "item1", "status": "running", "job_id": "old"}],
        }), encoding="utf-8")

        loaded = server._load_queue()

        self.assertTrue(loaded["running"])
        self.assertEqual(loaded["items"][0]["status"], "pending")
        self.assertNotIn("job_id", loaded["items"][0])


if __name__ == "__main__":
    unittest.main()
