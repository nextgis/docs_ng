# Typesense search tests

Run the unit tests from the project root.

```bash
python -m unittest discover -s tests -v
```

Build the local Typesense image once, then run the integration tests.

```bash
docker compose -f search/compose.yaml build
python -m unittest discover -s tests -p typesense_integration.py -v
```

## Add a regression scenario

1. Copy an example such as `tests/fixtures/search/ru/ranking.toml`.
2. Set `[rules]` with the input text for `aliases`, `module_priorities` or
   `page_priorities`. Omitted rules start empty. List the test records under
   `[[documents]]`. A record with `id = "atlas"` defaults to `/fixture_ungrouped/atlas.html`;
   use `url` for another path or a section anchor.
3. Add a `[[queries]]` block with the search `query` and the `expected` IDs
   in order. A sublist of IDs allows any order within a tie. Use `expected = []`
   to check an empty result and `params` to override search options for a query.
4. Run the new scenario by its filename stem, confirm the expected failure,
   then rerun after changing the implementation.

```bash
python -m unittest discover -s tests -p typesense_integration.py -k ranking -v
```
