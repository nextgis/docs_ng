# Local Typesense search

Run these commands from the `docs_ng` root.

Copy the example configuration.

```bash
cp .env.example .env
```

Start Typesense and check that it is ready.

```bash
docker compose --env-file .env -f search/compose.yaml up -d --build
curl --fail http://127.0.0.1:8108/health
```

Generate the browser configuration with a search-only key.

```bash
python scripts/typesense_search.py configure --language en --output build/typesense/search-config.json
```

Start the documentation build.

```bash
npm run build:assets
pybabel compile --directory=source/locale --domain=messages
pybabel compile --directory=source/locale --domain=sphinx
sphinx-autobuild source build
```

After building the documentation or changing the search settings, update the
index in another terminal.

```bash
python scripts/typesense_search.py local build --language en
```

Edit aliases in `search/aliases.txt`. Put one group on each line and separate its
variants with `|`.

```text
NGW | NextGIS Web
basemap | base map
```

- `search/module-priorities.txt` sets the weight for a module.
- `search/page-priorities.txt` sets page weights and pins results for exact queries.

```text
# search/module-priorities.txt
docs_ngweb 40

# search/page-priorities.txt
docs_ngweb/source/admin_interface.html 100

docs_ngweb/source/feature_table.html#table-search-filter 100 filter | filtering
docs_ngconnect/source/filter.html 90 filter | filtering
```

When text relevance is equal, page weight ranks results first, followed by
module weight. The default weight is zero.

A page path sets the weight for all of its sections. Add a `#fragment` to
target a single section.
