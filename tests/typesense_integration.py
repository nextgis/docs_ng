"""Run against a disposable Typesense 30.2 container on an ephemeral port."""

import io
import json
import os
import subprocess
import time
import tomllib
from contextlib import redirect_stdout
from unittest import SkipTest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

from search_fixtures import FIXTURES, LANGUAGE
from test_typesense_search import ALIAS, WorkspaceCase, document

from scripts import typesense_search as search

WEB_GPX = "/fixture_web/tracks.html#gpx"
MOBILE_GPX = "/fixture_mobile/tracks.html#gpx"
CASE_PATHS = sorted((FIXTURES / LANGUAGE).glob("*.toml"))


class TypesenseIntegrationTests(WorkspaceCase):
    @classmethod
    def setUpClass(cls):
        if not CASE_PATHS:
            raise SkipTest(f"No Typesense search scenarios for {LANGUAGE}")

        cls.admin_key = uuid4().hex
        name = "docs-typesense-test-" + uuid4().hex[:12]
        subprocess.run(
            [
                "docker",
                "run",
                "--pull",
                "never",
                "--rm",
                "-d",
                "--name",
                name,
                "-p",
                "127.0.0.1::8108",
                "--tmpfs",
                "/data",
                "nextgis-docs-search:30.2",
                "--data-dir=/data",
                "--api-key=" + cls.admin_key,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=30,
        )
        cls.addClassCleanup(
            subprocess.run,
            ["docker", "stop", name],
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=20,
        )
        binding = subprocess.check_output(
            ["docker", "port", name, "8108/tcp"], text=True, timeout=10
        ).strip()
        if not binding.startswith("127.0.0.1:"):
            raise RuntimeError(f"Expected a loopback port, got {binding}")
        cls.host = "http://" + binding
        opener = build_opener(ProxyHandler({}))

        def direct(*args, **kwargs):
            try:
                return opener.open(*args, **kwargs)
            except HTTPError as error:
                error.close()
                raise

        cls.enterClassContext(patch.object(search, "urlopen", direct))
        cls.client = search.TypesenseClient(cls.host, cls.admin_key, timeout=2)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with direct(cls.host + "/health", timeout=2) as response:
                    if json.load(response).get("ok"):
                        return
            except (URLError, OSError):
                pass
            time.sleep(0.2)
        subprocess.run(["docker", "logs", "--tail", "20", name], check=False, timeout=5)
        raise RuntimeError("The isolated Typesense container did not become ready")

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.write(
            ".env", f"TYPESENSE_HOST={self.host}\nTYPESENSE_API_KEY={self.admin_key}\n"
        )

    def write_rules(self, *, aliases="", module_priorities="", page_priorities=""):
        self.write("search/aliases.txt", aliases)
        self.write("search/module-priorities.txt", module_priorities)
        self.write("search/page-priorities.txt", page_priorities)

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            result = search.main(list(args))
        self.assertEqual(result, 0, output.getvalue())
        return output.getvalue()

    def export(self, rows):
        self.records.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8",
        )

    def hits(self, collection, query, *, client=None, **params):
        client = client or self.client
        query_string = urlencode(
            {**search.SEARCH_PARAMETERS, "q": query, "per_page": 25, **params}
        )
        result = client.json(
            "GET", f"/collections/{collection}/documents/search?{query_string}"
        )
        return [hit["document"] for hit in result["hits"]]

    def ids(self, collection, query, **params):
        return [row["id"] for row in self.hits(collection, query, **params)]

    def prepare(self, name):
        self.cli(
            "prepare",
            str(self.records),
            "--language",
            LANGUAGE,
            "--collection",
            name,
            "--base-url",
            "https://docs.example.test/",
            "--state",
            str(self.state),
        )

    def publish(self):
        return self.cli("publish", "--state", str(self.state))

    def run_search_case(self, name, *, documents, queries, rules=None):
        self.assertTrue(queries, "A search scenario must include at least one query")
        self.write_rules(**(rules or {}))
        records = []
        for row in documents:
            fields = dict(row)
            doc_id = fields.pop("id")
            url = fields.pop("url", f"/fixture_ungrouped/{doc_id}.html")
            records.append(document(doc_id, url, **fields))
        self.export(records)
        collection = f"{ALIAS}_case_{name}"
        self.prepare(collection)

        for check in queries:
            query = check["query"]
            params = check.get("params", {})
            expected = check["expected"]
            with self.subTest(query=query, params=params):
                actual = self.ids(collection, query, **params)
                groups = [part if isinstance(part, list) else [part] for part in expected]
                message = f"Expected {expected!r}, got {actual!r}"
                offset = 0
                for group in groups:
                    end = offset + len(group)
                    self.assertCountEqual(actual[offset:end], group, message)
                    offset = end
                self.assertEqual(len(actual), offset, message)

    def test_publish_changes_rules_only_after_switch_and_keeps_previous_index(self):
        first, second, third = (f"{ALIAS}_publication{i}" for i in range(1, 4))
        query = "export gpx"
        self.write_rules(
            aliases="base map | background",
            page_priorities=f"{WEB_GPX} 100 {query}",
        )
        self.export(
            [
                document("basemap", "/fixture_ungrouped/map.html#base", content="base map"),
                document("web-gpx", WEB_GPX, heading=query),
                document("mobile-gpx", MOBILE_GPX, heading="download gpx"),
            ]
        )
        self.prepare(first)
        self.assertNotIn(ALIAS, search.collection_aliases(self.client))
        self.publish()
        self.addCleanup(self.client.json, "DELETE", f"/aliases/{ALIAS}")
        self.write_rules(
            aliases="base map | navigation",
            page_priorities=f"{MOBILE_GPX} 100 {query}",
        )
        self.prepare(second)
        self.assertEqual(search.collection_aliases(self.client)[ALIAS], first)
        self.assertEqual(self.ids(ALIAS, query), ["web-gpx"])
        self.assertEqual(
            self.hits(ALIAS, query)[0]["url"], "https://docs.example.test" + WEB_GPX
        )
        self.assertEqual(self.ids(ALIAS, "background"), ["basemap"])
        self.publish()
        self.assertEqual(self.ids(ALIAS, query), ["mobile-gpx", "web-gpx"])
        self.assertEqual(self.ids(ALIAS, "background"), [])
        self.assertEqual(self.ids(ALIAS, "navigation"), ["basemap"])

        self.prepare(third)
        self.assertEqual(search.collection_aliases(self.client)[ALIAS], second)
        self.publish()
        self.assertEqual(search.collection_aliases(self.client)[ALIAS], third)
        self.assertEqual(
            self.client.json("GET", f"/collections/{second}")["name"], second
        )
        for path in (
            f"/collections/{first}",
            f"/curation_sets/{first}_curations",
            f"/synonym_sets/{first}_synonyms",
        ):
            with (
                self.subTest(path=path),
                self.assertRaises(search.SearchError) as caught,
            ):
                self.client.json("GET", path)
            self.assertEqual(caught.exception.status_code, 404)

    def test_local_config_uses_branch_alias_and_search_only_key(self):
        self.write_rules(aliases="base map | background")
        self.export([document("basemap", "/fixture_ungrouped/map.html", heading="base map")])
        config_path = self.root / "browser.json"
        self.cli(
            "local",
            str(self.root),
            "--language",
            LANGUAGE,
            "--config-output",
            str(config_path),
        )
        self.addCleanup(self.client.json, "DELETE", f"/aliases/{ALIAS}")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(config["collection"], ALIAS)
        self.assertEqual(config["endpoint"], self.host)
        key = search.TypesenseClient(config["endpoint"], config["apiKey"])
        self.assertEqual(self.ids(ALIAS, "background", client=key), ["basemap"])

        configured_path = self.root / "browser-configured.json"
        self.cli("configure", "--language", LANGUAGE, "--output", str(configured_path))
        configured = json.loads(configured_path.read_text(encoding="utf-8"))
        self.assertEqual(configured["collection"], ALIAS)
        configured_key = search.TypesenseClient(
            configured["endpoint"], configured["apiKey"]
        )
        self.assertEqual(
            self.ids(ALIAS, "background", client=configured_key), ["basemap"]
        )
        physical = search.collection_aliases(self.client)[ALIAS]
        self.assertEqual(self.ids(physical, "background"), ["basemap"])
        with self.assertRaises(search.SearchError) as caught:
            self.ids(physical, "background", client=configured_key)
        self.assertIn(caught.exception.status_code, (401, 403))
        with self.assertRaises(search.SearchError) as caught:
            key.json("GET", "/keys")
        self.assertIn(caught.exception.status_code, (401, 403))


def search_test(case_path):
    def test(self):
        with case_path.open("rb") as file:
            self.run_search_case(case_path.stem, **tomllib.load(file))

    return test


for case_path in CASE_PATHS:
    setattr(TypesenseIntegrationTests, f"test_search_{case_path.stem}", search_test(case_path))
