# Translations

Runciter uses gettext. UI strings are wrapped with `_()` / `ngettext()` from
`runciter.i18n`; catalogs live here and are compiled into
`src/runciter/locale/<lang>/LC_MESSAGES/runciter.mo` (gitignored, rebuilt by
`make translations` or by the packaging build).

## Files

| File | Purpose |
|---|---|
| `runciter.pot` | Template generated from the sources. Never edit by hand. |
| `es.po` | Spanish catalog (the first translation). |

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

1. `cp po/runciter.pot po/xx.po` and fill in the header (`Language`, `Language-Team`, `Plural-Forms`).
2. Translate, then `make translations` and run with `LANGUAGE=xx .venv/bin/runciter`.
3. `make test` must pass before opening the pull request.
