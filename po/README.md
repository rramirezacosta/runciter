# Translations

Runciter uses gettext. UI strings are wrapped with `_()` / `ngettext()` from
`runciter.i18n`; catalogs live here and are compiled into
`src/runciter/locale/<lang>/LC_MESSAGES/runciter.mo` (gitignored, rebuilt by
`make translations` or by the packaging build).

## Files

| File | Purpose |
|---|---|
| `runciter.pot` | Template generated from the sources. Never edit by hand. |
| `<lang>.po` | One catalog per language, named after the gettext language code (`de.po`, `es.po`, `zh.po`, `sr@latin.po`, …). |

There is a catalog for every language team GNOME ships (see
`l10n.gnome.org/languages`), 152 in total: `ls po/*.po` lists them all.
English variants (`en_GB`, `en_AU`, …) are not catalogued because English is
the source language, and `zh.po` is Simplified Chinese (GNOME's `zh_CN`).
A catalog that is empty or incomplete simply falls back to English.

The language is selected from the environment (`LANGUAGE`, then `LC_ALL` /
`LANG`), so `LANGUAGE=de .venv/bin/runciter` runs the app in German. Untranslated
or fuzzy entries fall back to English.

## Updating a catalog

```sh
make pot                                       # regenerate the template
msgmerge --update --backup=none po/es.po po/runciter.pot
# translate the new/fuzzy entries in po/es.po
make translations                              # compile the .mo files
make test                                      # tests/test_i18n.py validates the catalogs
```

`make pot` needs `xgettext`; `make translations` needs `msgfmt` (gettext).

## Rules the tests enforce

`tests/test_i18n.py` fails on:

- `_()` around an f-string. Use `_("… {} …").format(value)` instead, so
  translators see the whole sentence with stable placeholders.
- A catalog that fails `msgfmt --check` (broken placeholders, syntax).
- A compiled catalog that no longer loads.

Additional conventions:

- Keep `{}` / `{name}` placeholders exactly as in the template, including
  their count. `python-brace-format` entries are checked for placeholder
  mismatches.
- Use `ngettext()` for anything that changes with a count; do not build plurals
  by concatenation.
- Short technical strings assembled from units ("2 vCPU", "34%", byte and port
  counters) are intentionally formatted values, not translatable messages.
- If a translation is uncertain, leave it marked `fuzzy` rather than shipping a
  guess; fuzzy entries fall back to English at runtime.

## Adding a language

1. `cp po/runciter.pot po/xx.po` and fill in the header (`Language`,
   `Language-Team`, `Plural-Forms`). Keep the template's first line, which is
   marked `fuzzy`, out of the new catalog: the header must not be fuzzy.
2. Translate, then `make translations` and run with `LANGUAGE=xx .venv/bin/runciter`.
3. `make test` must pass before opening the pull request.
