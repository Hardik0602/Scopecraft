---
name: synthetic-test-data
description: Use when writing scopecraft tests, fixtures, spike scripts, example prompts or the seeded-leak corpus. Gives the fixed synthetic names, fake-secret rules and fixture layout so no real client data or real keys are used.
---

# Synthetic test data

Never use real client code, company names, instance hosts or keys. Never read `.env*`, `~/.scopecraft/` or a real redaction map to build a fixture.

## Fixed synthetic universe (reuse these so tests stay consistent)
- Companies: `Acme Widgets`, `Globex Corp`, `Initech`.
- Scopes and tables: `x_acme_widget`, `x_acme_widget_order`, `x_globex_hr_case`.
- Custom fields: `u_acme_priority`, `u_acme_cost_center`, `u_globex_badge_id`.
- Company terms: `AcmeLink`, `Project Bluebird`.
- Hosts: `acme-dev.service-now.example`, `globex.example.internal`. Use only `.example`, `.test` or `.invalid` domains.
- Emails: `jane.doe@acme.example`.
- sys_ids: 32 hex chars with a visible pattern, e.g. `a1a1a1a1b2b2b2b2c3c3c3c3d4d4d4d4`.
- Out-of-the-box names that must NOT be redacted: `incident`, `task`, `sys_user`, `sys_id`, `GlideRecord`, `GlideAjax`, `gs`, `current`, `g_form`.

## Fake secrets
- Shape them like real formats so detectors fire, but mark them fake: `nvapi-FAKE000000000000000000000000000000000000000000000000000000`, `gsk_FAKE00000000000000000000000000000000000000000000000000`, `Bearer FAKE.TOKEN.VALUE`, `password = "FAKE-p@ss-001"`, a PEM block whose body starts `FAKEKEY`.
- In tests set the key with `monkeypatch.setenv("SCOPECRAFT_CLOUD_API_KEY", "gsk_FAKE...")`. Never read the real environment variable.
- Mock all HTTP with `respx` or `httpx.MockTransport`. No test calls a real cloud endpoint or LM Studio; tests that need the cloud route use the made-up provider in `tests/config_fixture.py` unless marked `@pytest.mark.network` and skipped by default.

## Seeded-leak corpus (M0 S8, M5)
- Location: `tests/fixtures/leak_corpus/`. Each file is a realistic ServiceNow script (Business Rule, Script Include, Client Script, REST message) using the names above.
- `tests/fixtures/leak_corpus/seeds.yaml` lists every seeded identifier and secret per file. The leak test asserts none appear in any captured outbound payload, including tool calls, tool results and history.

## Fixture paths
- Build project folders (`.scopecraft/`, `config.yaml`) at test time under `tmp_path`, not as committed files.
- Build the fixture docs git repo at test time with `git init` in `tmp_path`.