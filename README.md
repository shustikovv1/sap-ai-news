# Сайт-лента SAP AI

Статическое зеркало канала [@sap_ai_news](https://t.me/sap_ai_news) для поисковиков (Яндекс и Google).

Канонический адрес после публикации на GitHub Pages:

https://shustikovv1.github.io/sap-ai-news/

Свой домен можно подключить позже, поменяв `base_url` в `config.json`.

## Сборка

```bash
# Перечитать https://t.me/s/sap_ai_news и пересобрать docs/
python3 /workspace/sap_ai_news/site/build.py --sync

# Пересобрать из cache/posts.json, без сети
python3 /workspace/sap_ai_news/site/build.py
```

Выход: `docs/` (удобно для GitHub Pages: ветка `main`, папка `/docs`).

## Публикация

```bash
python3 /workspace/sap_ai_news/site/publish.py
# или
/workspace/sap_ai_news/site/publish.sh
```

Скрипт делает `--sync` и, если в `site/` настроен git remote `origin` с рабочими учётными данными, пушит в https://github.com/shustikovv1/sap-ai-news (ветка `main`). GitHub Pages отдаёт папку `docs/`.

Workflow: `.github/workflows/pages.yml` (artifact из `docs/` + `actions/deploy-pages`).
В репозитории один раз выберите источник Pages:

- Settings → Pages → Source: **GitHub Actions**, или
- Settings → Pages → **Deploy from a branch**, branch `main`, folder `/docs`.

Коннектор cursor-github не умеет создавать файлы и включать Pages через API. Без `git push` рутина обновляет только локальный `docs/`.

## Верификация в Яндекс Вебмастере и Google Search Console

1. После того как сайт откроется по URL, добавьте его в [Google Search Console](https://search.google.com/search-console) и [Яндекс Вебмастер](https://webmaster.yandex.ru/).
2. Выберите проверку через meta-тег **или** через HTML-файл.
3. Meta-тег: впишите код в `config.json` (`google_site_verification` / `yandex_verification`) и пересоберите сайт.
4. Файл: положите выданный `google*.html` или `yandex_*.html` в каталог `verify/` и пересоберите — файл попадёт в корень `docs/`.
5. Отправьте `sitemap.xml` (адрес: `{base_url}/sitemap.xml`).

## Структура

- `build.py` — генератор, стандартная библиотека Python (Pillow нужен только для og.png и favicon PNG).
- `style.css` — оформление, без внешнего JS.
- `cache/posts.json` — кэш разобранных постов.
- `docs/` — готовый сайт: `index.html`, `posts/<id>.html`, `sitemap.xml`, `robots.txt`, `rss.xml`.
