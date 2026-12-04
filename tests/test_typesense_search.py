import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import quote

from search_fixtures import LANGUAGE

from scripts import typesense_search as search

HOST = "http://127.0.0.1:8108"
ALIAS = f"nextgis_docs_search_{LANGUAGE}"
EXTERNAL_COLLECTION = "external_collection"
CURRENT = ALIAS + "_current"
PREVIOUS = ALIAS + "_previous"
PAGE = "/fixture_web/page.html"
ANCHOR = PAGE + "#fixture-section"


def document(doc_id="export", url=ANCHOR, **fields):
    return {
        "id": doc_id,
        "heading": "Example heading",
        "title": "Example title",
        "content": "Example content",
        "url": url,
        "path": url.lstrip("/").split("#", 1)[0],
        "language": LANGUAGE,
        **fields,
    }


def collection(name=CURRENT, *, stem=False, curated=True, published=False):
    result = {
        "name": name,
        "num_documents": 1,
        "fields": [{"name": field, "locale": LANGUAGE, "stem": stem}
                   for field in ("heading", "title", "content")],
        "metadata": {"nextgis_docs_search": {"language": LANGUAGE, "published": published}},
        "synonym_sets": [] if stem else [name + "_synonyms"],
        "curation_sets": [name + "_curations"] if curated else [],
    }
    return result


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(tmp)
        self.enterContext(patch.object(search, "PROJECT_ROOT", self.root))
        self.settings = self.root / "search"
        self.settings.mkdir()
        self.write("search/aliases.txt", "term | sample phrase\n")
        self.write("search/module-priorities.txt", "fixture_web 40\nfixture_account 50\n")
        self.write("search/page-priorities.txt", f"{ANCHOR} 100 export\n")
        self.records = self.write("typesense-docs.jsonl", json.dumps(document()) + "\n")
        self.state = self.root / "state.json"

    def write(self, name, text, encoding="utf-8"):
        path = self.root / name
        path.write_text(text, encoding=encoding)
        return path

    def prepared_state(self, **overrides):
        value = {"version": 1, "host": HOST, "collection": CURRENT, "language": LANGUAGE,
                     "document_count": 1, "verified": True, "stem": False, "curated": True}
        value.update(overrides)
        self.state.write_text(json.dumps(value), encoding="utf-8")
        return value


class InputTests(WorkspaceCase):
    def test_collection_and_endpoint_validation(self):
        self.assertEqual(search.validate_collection(ALIAS + "_build-15", LANGUAGE), ALIAS + "_build-15")
        self.assertEqual(search.validate_url("https://example.test/", endpoint=True), "https://example.test")
        self.assertEqual(search.validate_url("/typesense/"), "/typesense")
        for invalid in [ALIAS, ALIAS + "_", ALIAS + "_4/5", EXTERNAL_COLLECTION, f"nextgis_docs_{LANGUAGE}"]:
            with self.subTest(invalid=invalid), self.assertRaises(search.SearchError):
                search.validate_collection(invalid, LANGUAGE)
        for invalid in ["/proxy", "ftp://example.test", "https://u:pw@example.test",
                        "http://example.test?q=test", "https://example.test/#section", "http://[bad"]:
            with self.subTest(invalid=invalid), self.assertRaises(search.SearchError):
                search.validate_url(invalid, endpoint=True)

    def test_reads_unicode_and_distinct_sections_with_empty_body(self):
        intro = document("intro", PAGE, content="45°")
        section = document(content="")
        self.records.write_text("\n" + json.dumps(intro, ensure_ascii=False) + "\n"
                                + json.dumps(section, ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertEqual(search.read_records(self.records, LANGUAGE), [intro, section])

    def test_invalid_export_is_rejected(self):
        cases = [
            ([], "empty documentation index"),
            ([[]], "must be a JSON object"),
            ([document(heading=" ")], "invalid heading"),
            ([document(section=4)], "invalid section"),
            ([document(language="und")], "different language"),
            ([document(), document(url=PAGE)], "duplicate id"),
        ] + [([document(url=url)], "invalid URL") for url in
             ("//another.test/page", "page.html", "ftp://another.test/page", "https://u:p@another.test/page")]
        for rows, message in cases:
            with self.subTest(rows=rows), self.assertRaisesRegex(search.SearchError, message):
                search.validate_records(rows, LANGUAGE)
        self.records.write_text("\nnot JSON\n", encoding="utf-8")
        with self.assertRaisesRegex(search.SearchError, "JSON on input line 2"):
            search.read_records(self.records, LANGUAGE)

    def test_aliases_preserve_spelling_case_and_phrase_boundaries(self):
        aliases = self.write("search/aliases.txt", "  # Comment\n\nNGW | NextGIS Web\nÅ | ångström\n",
                             encoding="utf-8-sig")
        groups = search.load_synonyms(aliases, LANGUAGE)
        self.assertEqual([group["synonyms"] for group in groups], [["NGW", "NextGIS Web"], ["Å", "ångström"]])
        self.assertTrue(all(group["locale"] == LANGUAGE for group in groups))

    def test_aliases_support_many_groups_without_manual_ids(self):
        path = self.write("search/aliases.txt", "\n".join(f"term {i} | alias {i}" for i in range(3000)))
        groups = search.load_synonyms(path, LANGUAGE)
        self.assertEqual(len(groups), 3000)
        self.assertEqual(len({group["id"] for group in groups}), 3000)

    def test_alias_errors_report_line_number(self):
        for text in ("alone", "one |", "one || two", "one | ONE", "[aliases]"):
            path = self.write("search/aliases.txt", "# comment\n" + text)
            with self.subTest(text=text), self.assertRaisesRegex(search.SearchError, "aliases.txt:2:"):
                search.load_synonyms(path, LANGUAGE)


class PriorityTests(WorkspaceCase):
    def test_page_weight_precedes_module_and_anchor_overrides_page(self):
        init = document("intro", PAGE)
        appendix = document("appendix", PAGE + "#appendix")
        main = document()
        quickstart = document("quickstart", "/fixture_account/start.html")
        web = document("web", "/fixture_web/another.html")
        other = document("other", "/other.html")
        self.write("search/page-priorities.txt", f"{PAGE} 1000\n{ANCHOR} 1001\n")
        rules = search.apply_priorities([init, appendix, main, quickstart, web, other], self.settings)
        self.assertEqual(rules, [])
        self.assertEqual(init["priority"], appendix["priority"])
        order = [main, init, quickstart, web, other]
        for higher, lower in zip(order, order[1:]):
            self.assertGreater(higher["priority"], lower["priority"])
        self.assertEqual(other["priority"], 0)

    def test_exact_phrases_pin_one_section_per_target_sorted_by_weight(self):
        mobile = document("mobile", "/fixture_mobile/tracks.html#gpx")
        anchor = "data–gpx"
        web = document("web", PAGE + "#" + quote(anchor))
        intro = document("intro", PAGE)
        self.write("search/page-priorities.txt", "# A comment can mention a #fragment\n"
                   f"{mobile['url']} 90 EXPORT TO GPX | download gpx\n"
                   f"{PAGE}#{anchor} 1000 export  to gpx\n"
                   f"{PAGE} 1000 export to gpx | export\n")
        rules = search.apply_priorities([mobile, web, intro], self.settings)
        by_phrase = {rule["rule"]["query"]: rule for rule in rules}
        self.assertEqual(by_phrase["export to gpx"]["rule"]["match"], "exact")
        self.assertEqual(by_phrase["export to gpx"]["includes"], [
            {"id": "web", "position": 1}, {"id": "intro", "position": 2},
            {"id": "mobile", "position": 3},
        ])
        self.assertEqual(by_phrase["export"]["includes"], [{"id": "intro", "position": 1}])
        self.assertEqual(by_phrase["download gpx"]["includes"], [{"id": "mobile", "position": 1}])
        self.assertEqual(web["priority"], intro["priority"])

    def test_missing_targets_warn_and_page_without_intro_still_pins(self):
        self.write("search/page-priorities.txt", f"{PAGE} 100 export\n{PAGE}#missing 900 missing\n")
        with redirect_stderr(io.StringIO()) as log:
            rules = search.apply_priorities([document()], self.settings)
        self.assertIn("page-priorities.txt:2:", log.getvalue())
        self.assertIn("#missing is not in this index", log.getvalue())
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["includes"], [{"id": "export", "position": 1}])

    def test_priority_errors_report_file_and_line(self):
        cases = [
            ("module", "fixture_web 40 extra", 1),
            ("module", "fixture/web 40", 1),
            ("module", "fixture_web 40\nfixture_web 50", 2),
            ("page", f"{PAGE} foo", 1),
            ("page", f"{PAGE} -1", 1),
            ("page", f"{PAGE} 2147483648", 1),
            ("page", f"{PAGE} 1 one |", 1),
            ("page", f"{PAGE} 1 one | One", 1),
            ("page", f"{PAGE} 1 one\n{PAGE} 2 One", 2),
            ("page", f"{PAGE} 1\n{PAGE} 2", 2),
            ("page", f"https://site.test{PAGE} 1", 1),
            ("page", f"{PAGE}# 1", 1),
        ]
        for kind, text, line in cases:
            filename = f"{kind}-priorities.txt"
            with self.subTest(text=text):
                file = self.settings / filename
                before = file.read_text(encoding="utf-8")
                try:
                    file.write_text(text, encoding="utf-8")
                    with self.assertRaisesRegex(search.SearchError, f"{filename}:{line}:"):
                        search.apply_priorities([document()], self.settings)
                finally:
                    file.write_text(before, encoding="utf-8")


class ClientTests(unittest.TestCase):
    def test_transport_detects_http_transport_and_bad_json_without_exposing_secrets(self):
        client = search.TypesenseClient(HOST, "private-key")
        failure = HTTPError(HOST + "/keys", 401, "secret body", None, io.BytesIO(b"private-key"))
        self.addCleanup(failure.close)
        for exception, expected in ((failure, "HTTP 401"),
                                    (URLError(ConnectionRefusedError("private-key")), "ConnectionRefusedError")):
            with self.subTest(exception=exception), patch.object(search, "urlopen", side_effect=exception):
                with self.assertRaisesRegex(search.SearchError, expected) as caught:
                    client.json("GET", "/keys")
                self.assertNotIn("private-key", str(caught.exception))
                if exception is failure:
                    self.assertEqual(caught.exception.status_code, 401)
        for body, message in [("{", "malformed JSON"), ("[]", "unexpected JSON response")]:
            with patch.object(client, "request", return_value=body), self.assertRaisesRegex(search.SearchError, message):
                client.json("GET", "/aliases")

    def test_search_key_scoped_to_language_and_admin_key_is_refused(self):
        client = Mock(host=HOST, api_key="admin")
        client.json.return_value = {"value": "public"}
        config = search.create_search_config(client, LANGUAGE, endpoint="/typesense/")
        _, _, data = client.json.call_args.args
        self.assertEqual(data["actions"], ["documents:search"])
        self.assertEqual(data["collections"], [ALIAS])
        self.assertEqual(config, {"apiKey": "public", "endpoint": "/typesense",
                                  "collection": ALIAS, "language": LANGUAGE})
        with self.assertRaisesRegex(search.SearchError, "administrative key"):
            search.create_search_config(client, LANGUAGE, existing_key="admin")


class IndexLifecycleTests(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.client = Mock(host=HOST)
        self.client.request.return_value = '{"success": true}\n'
        self.metadata = collection()
        self.aliases = {ALIAS: PREVIOUS}
        self.client.json.side_effect = self.api

    def api(self, method, path, payload=None, **options):
        if (method, path) == ("GET", "/aliases"):
            return {"aliases": [{"name": name, "collection_name": value}
                                for name, value in self.aliases.items()]}
        if (method, path) == ("GET", "/collections/" + CURRENT):
            return self.metadata
        if (method, path) == ("GET", "/collections"):
            return []
        if (method, path) == ("PUT", "/aliases/" + ALIAS):
            self.aliases[ALIAS] = payload["collection_name"]
            return {"name": ALIAS, **payload}
        return {}

    def prepare(self, **kwargs):
        return search.prepare_index(self.client, self.records, LANGUAGE, CURRENT, self.state, **kwargs)

    def test_prepare_configures_both_sets_and_preserves_anchor_on_published_url(self):
        model = self.prepare(base_url="https://docs.example.test/")
        imported = json.loads(self.client.request.call_args.args[2].decode())
        self.assertEqual(imported["url"], "https://docs.example.test" + ANCHOR)
        self.assertEqual(imported["id"], "export")
        self.assertEqual(model, json.loads(self.state.read_text(encoding="utf-8")))
        self.assertTrue(model["verified"] and model["curated"])
        self.client.json.assert_any_call("PATCH", "/collections/" + CURRENT, {
            "synonym_sets": [CURRENT + "_synonyms"], "curation_sets": [CURRENT + "_curations"],
        })
        self.assertEqual(self.aliases[ALIAS], PREVIOUS)

    def test_prepare_rejects_reusing_input_as_state_without_overwriting_export(self):
        original = self.records.read_bytes()
        with self.assertRaisesRegex(search.SearchError, "paths must be different"):
            search.prepare_index(self.client, self.records, LANGUAGE, CURRENT, self.records)
        self.assertEqual(self.records.read_bytes(), original)
        self.client.json.assert_not_called()
        self.client.request.assert_not_called()

    def test_invalid_priorities_remove_stale_state_before_contacting_server(self):
        self.prepared_state(collection=PREVIOUS)
        self.write("search/page-priorities.txt", f"{ANCHOR} high\n")
        with self.assertRaisesRegex(search.SearchError, "page-priorities.txt:1"):
            self.prepare()
        self.assertFalse(self.state.exists())
        self.assertEqual(self.aliases[ALIAS], PREVIOUS)
        self.client.json.assert_not_called()
        self.client.request.assert_not_called()

    def test_empty_setting_files_keep_stemming_and_attach_no_sets(self):
        self.write("search/aliases.txt", "# empty\n")
        self.write("search/page-priorities.txt", "")
        self.metadata = collection(stem=True, curated=False)
        state = self.prepare()
        self.assertTrue(state["stem"])
        self.assertFalse(state["curated"])
        self.assertFalse(any(call.args[0] in {"PUT", "PATCH"} for call in self.client.json.call_args_list))

    def test_import_failures_clear_previous_state_and_delete_only_candidate_resources(self):
        for body, message in [("", "response count"), ("not JSON\n", "Malformed import"),
                              ('{"success": false, "error": "private"}', "rejected document 1")]:
            with self.subTest(body=body):
                self.prepared_state(collection=PREVIOUS)
                self.client.reset_mock()
                self.client.request.return_value = body
                with self.assertRaisesRegex(search.SearchError, message) as caught:
                    self.prepare()
                self.assertFalse(self.state.exists())
                self.assertNotIn("private", str(caught.exception))
                self.assertEqual(self.aliases[ALIAS], PREVIOUS)
                deletions = [call.args[1] for call in self.client.json.call_args_list if call.args[0] == "DELETE"]
                self.assertCountEqual(deletions, [f"/collections/{CURRENT}",
                    f"/synonym_sets/{CURRENT}_synonyms", f"/curation_sets/{CURRENT}_curations"])

    def test_existing_or_referenced_candidate_is_never_deleted_on_failure(self):
        def conflict(method, path, payload=None, **opts):
            if (method, path) == ("POST", "/collections"):
                raise search.SearchError("Already exists", 409)
            return self.api(method, path, payload, **opts)

        self.client.json.side_effect = conflict
        with self.assertRaisesRegex(search.SearchError, "Already exists"):
            self.prepare()
        self.assertFalse(any(call.args[0] == "DELETE" for call in self.client.json.call_args_list))

        self.client.reset_mock()
        self.client.json.side_effect = self.api
        self.client.request.return_value = ""
        self.aliases["preview"] = CURRENT
        with self.assertRaisesRegex(search.SearchError, "response count"):
            self.prepare()
        self.assertFalse(any(call.args[0] == "DELETE" for call in self.client.json.call_args_list))

    def test_wrong_count_schema_or_missing_set_cannot_publish(self):
        cases = [({"num_documents": 2}, "document count"),
                 ({"fields": [{"name": "heading", "locale": "und", "stem": False}]}, "language schema"),
                 ({"synonym_sets": []}, "missing its synonym set"),
                 ({"curation_sets": []}, "missing its curation set")]
        self.prepared_state()
        for change, message in cases:
            self.metadata = {**collection(), **change}
            with self.subTest(change=change), self.assertRaisesRegex(search.SearchError, message):
                search.publish_index(self.client, self.state)
            self.assertEqual(self.aliases[ALIAS], PREVIOUS)

    def test_invalid_state_has_no_server_side_effects(self):
        for change in ({"host": "https://wrong.test"}, {"document_count": True}, {"verified": False},
                       {"collection": EXTERNAL_COLLECTION}, {"curated": "false"}, {"stem": 0}):
            self.prepared_state(**change)
            with self.subTest(change=change), self.assertRaises(search.SearchError):
                search.publish_index(self.client, self.state)
        self.client.json.assert_not_called()

    def test_alias_switch_can_retry_after_response_loss(self):
        self.prepared_state()

        def interrupted(method, path, payload=None, **opts):
            if (method, path) == ("PUT", "/aliases/" + ALIAS):
                state = json.loads(self.state.read_text(encoding="utf-8"))
                self.assertEqual(state["previous_collection"], PREVIOUS)
                self.api(method, path, payload, **opts)
                raise search.SearchError("Connection lost after the alias switch")
            return self.api(method, path, payload, **opts)

        self.client.json.side_effect = interrupted
        with self.assertRaisesRegex(search.SearchError, "Connection lost"):
            search.publish_index(self.client, self.state)
        self.assertEqual(self.aliases[ALIAS], CURRENT)
        self.client.json.side_effect = self.api
        result = search.publish_index(self.client, self.state)
        self.assertEqual(result["previous_collection"], PREVIOUS)

    def test_cleanup_error_after_switch_does_not_report_publication_failed(self):
        self.prepared_state()

        def failed_metadata(method, path, payload=None, **opts):
            if (method, path) == ("PATCH", "/collections/" + CURRENT):
                raise search.SearchError("Cannot update metadata", 500)
            return self.api(method, path, payload, **opts)

        self.client.json.side_effect = failed_metadata
        with redirect_stderr(io.StringIO()) as log:
            search.publish_index(self.client, self.state)
        self.assertEqual(self.aliases[ALIAS], CURRENT)
        self.assertIn("Search cleanup warning", log.getvalue())

    def test_legacy_state_without_new_fields_can_still_publish(self):
        state = self.prepared_state()
        del state["stem"], state["curated"]
        self.state.write_text(json.dumps(state), encoding="utf-8")
        self.metadata = collection(stem=True, curated=False)
        search.publish_index(self.client, self.state)
        self.assertEqual(self.aliases[ALIAS], CURRENT)


class CleanupTests(unittest.TestCase):
    def test_retention_keeps_prior_and_external_indexes_and_removes_owned_sets(self):
        client = Mock()
        obsolete = ALIAS + "_obsolete"
        referenced = ALIAS + "_referenced"
        client.json.side_effect = lambda method, path: {
            "aliases": [{"name": ALIAS, "collection_name": CURRENT},
                        {"name": "preview", "collection_name": referenced}]
        } if path == "/aliases" else {}
        names = [CURRENT, PREVIOUS, obsolete, referenced, EXTERNAL_COLLECTION, f"nextgis_docs_{LANGUAGE}_legacy"]
        snapshot = [collection(name, published=True) for name in names]
        foreign = collection(ALIAS + "_different_language", published=True)
        foreign["metadata"]["nextgis_docs_search"]["language"] = "und"
        snapshot.append(foreign)
        snapshot.extend([collection(ALIAS + "_preparing"), {"name": ALIAS + "_without_metadata"}])
        search.cleanup_collections(client, LANGUAGE, CURRENT, PREVIOUS, snapshot)
        deleted = [call.args[1] for call in client.json.call_args_list if call.args[0] == "DELETE"]
        self.assertCountEqual(deleted, [f"/collections/{obsolete}",
            f"/synonym_sets/{obsolete}_synonyms", f"/curation_sets/{obsolete}_curations"])

    def test_cleanup_stops_when_a_newer_publication_switches_the_alias(self):
        client = Mock()
        client.json.return_value = {"aliases": [{"name": ALIAS, "collection_name": ALIAS + "_newer"}]}
        search.cleanup_collections(client, LANGUAGE, CURRENT, PREVIOUS,
                                   [collection(ALIAS + "_obsolete", published=True)])
        client.json.assert_called_once_with("GET", "/aliases")


class CommandTests(WorkspaceCase):
    def test_configure_loads_dotenv_before_parsing_and_needs_no_admin_for_existing_key(self):
        self.write(".env", "TYPESENSE_HOST=https://private.test\nTYPESENSE_SEARCH_ENDPOINT=/typesense\n"
                          "TYPESENSE_SEARCH_API_KEY=public-test-key\n")
        out = self.root / "nested" / "browser.json"
        with patch.dict(os.environ, {}, clear=True), patch.object(search, "TypesenseClient") as server:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(search.main(["configure", "--language", LANGUAGE, "--output", str(out)]), 0)
            self.assertEqual(search.parser().parse_args(["configure", "--language", LANGUAGE, "--output", str(out)]).host,
                             "https://private.test")
        server.assert_not_called()
        config = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(config["endpoint"], "/typesense")
        self.assertEqual(config["collection"], ALIAS)

    def test_configure_preserves_process_environment_over_dotenv(self):
        self.write(".env", "TYPESENSE_HOST=https://from-file.test\nTYPESENSE_SEARCH_API_KEY=file-key\n")
        out = self.root / "browser.json"
        environment = {"TYPESENSE_HOST": "https://from-env.test", "TYPESENSE_SEARCH_API_KEY": "env-key"}
        with patch.dict(os.environ, environment, clear=True), redirect_stdout(io.StringIO()):
            self.assertEqual(search.main(["configure", "--language", LANGUAGE, "--output", str(out)]), 0)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), {
            "endpoint": "https://from-env.test", "apiKey": "env-key", "collection": ALIAS, "language": LANGUAGE,
        })

    def test_cli_errors_return_nonzero_and_do_not_create_browser_config(self):
        out = self.root / "browser.json"
        with patch.dict(os.environ, {}, clear=True), redirect_stderr(io.StringIO()) as log:
            self.assertEqual(search.main(["configure", "--language", LANGUAGE, "--output", str(out)]), 1)
        self.assertIn("Set TYPESENSE_API_KEY", log.getvalue())
        self.assertFalse(out.exists())
