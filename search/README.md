# Локальный поиск Typesense

Команды выполняются из корня `docs_ng`

Скопируйте локальные настройки:

```bash
cp .env.example .env
```

Запуск Typesense:

```bash
docker compose --env-file .env -f search/compose.yaml up -d --build
curl --fail http://127.0.0.1:8108/health
```

Создайте конфигурацию с отдельным поисковым ключом:

```bash
python scripts/typesense_search.py configure --language ru --output build/typesense/search-config.json
```

Запустите сборку документации:

```bash
npm run build:assets
pybabel compile --directory=source/locale --domain=messages
pybabel compile --directory=source/locale --domain=sphinx
sphinx-autobuild source build
```

После сборки или изменения настроек поиска обновите индекс в другом терминале:

```bash
python scripts/typesense_search.py local build --language ru
```

Алиасы редактируются в `search/aliases.txt`: одна группа на строку, варианты
разделяются `|`:

```text
базовая карта | подложка
трек | трэк
```

- `search/module-priorities.txt` общий вес модуля;
- `search/page-priorities.txt` вес страницы и правила для точных запросов.

```text
# search/module-priorities.txt
docs_ngweb 40

# search/page-priorities.txt
docs_ngweb/source/admin_interface.html 100

docs_ngweb/source/feature_table.html#table-search-filter 100 фильтрация | фильтр
docs_ngconnect/source/filter.html 90 фильтрация | фильтр
```

При равной текстовой релевантности сначала учитывается вес страницы, затем
вес модуля.

FБез правила вес равен нулю.

Путь до страницы задаёт вес всем её подразделам, а путь с `#якорем` одному подразделу.
