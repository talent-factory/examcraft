# E2E Tests - ExamCraft Frontend

## Übersicht

End-to-End Tests mit **Playwright** für kritische User-Flows in ExamCraft.

### Warum E2E-Tests?

Nach dem Browser-Kompatibilitätsproblem beim Chat-Export (Oktober 2025) haben wir E2E-Tests implementiert, um:

1. **Regressions verhindern** - Automatische Erkennung von Problemen bei GUI-Änderungen
2. **Cross-Browser-Kompatibilität** - Tests laufen auf Chromium, Firefox und WebKit (Safari)
3. **Kritische Flows absichern** - Download-Funktionalität, Authentication, etc.

## Test-Struktur

```
frontend/e2e/
├── fixtures/
│   └── auth.ts              # Authentication helpers & fixtures
├── smoke.spec.ts            # Smoke tests (no auth required, fast)
├── auth.spec.ts             # Authentication E2E tests (Login-Seite, Test-Login, Logout, Session)
├── api-connectivity.spec.ts # API connectivity tests (URL fix verification)
├── README.md                # Diese Datei
└── .auth/                   # Stored auth state (gitignored)
```

## Tests ausführen

### Alle E2E-Tests

```bash
bun run test:e2e
```

### Mit UI (interaktiv)

```bash
bun run test:e2e:ui
```

### Mit sichtbarem Browser (Debugging)

```bash
bun run test:e2e:headed
```

### Debug-Modus (Step-by-Step)

```bash
bun run test:e2e:debug
```

### Spezifischer Test

```bash
npx playwright test auth.spec.ts
```

### Nur ein Browser

```bash
npx playwright test --project=chromium
npx playwright test --project=firefox
npx playwright test --project=webkit
```

## Voraussetzungen

### 1. Backend muss laufen

```bash
docker-compose up -d backend postgres redis
```

### 2. Frontend muss laufen

```bash
bun start
# oder
docker-compose up -d frontend
```

### 3. Test-Daten einrichten

```bash
cd packages/core/backend
python scripts/setup_e2e_test_data.py
```

Die Tests verwenden:
- E2E Test-User: `e2e-test@example.com`; Anmeldung über den Test-Login `POST /api/v1/auth/test-login` (Backend mit `E2E_TEST_LOGIN=true`, nur in Dev-Umgebungen), kein Passwort-Formular mehr
- Test-Institution: E2E Test Institution (Professional Tier)
- Test-Dokument: e2e-test-document.pdf

### 4. Playwright Browser installieren (einmalig)

```bash
cd packages/core/frontend
npx playwright install
```

## Test-Abdeckung

### ✅ Smoke Tests (`smoke.spec.ts`)

- **Frontend Loading** - App lädt ohne Fehler
- **Login Page** - Form wird angezeigt
- **API Health** - Backend erreichbar
- **OpenAPI Docs** - Swagger UI verfügbar
- **Protected Routes** - Redirect zu Login
- **Static Assets** - Favicon, Manifest

### ✅ Authentication (`auth.spec.ts`)

- **Login Flow** - Test-Login (OIDC-Flow selbst ist nicht automatisierbar)
- **OAuth Buttons** - Google & Microsoft visibility
- **Logout** - Session termination
- **Session Persistence** - Stays logged in after reload
- **Protected Routes** - Redirect to login

### ✅ API Connectivity (`api-connectivity.spec.ts`)

- **Health Check** - Backend reachability
- **Protected Endpoints** - 401 without auth
- **URL Configuration** - No hardcoded localhost in production

### ✅ Git-Import (`git-import.spec.ts`, EXAMCRAFT-278/293)

- **Happy Path (gemockt)** - URL prüfen, Dateien auswählen, importieren (die drei
  Git-Endpunkte beantwortet `page.route`), danach ein Bibliotheksdokument für die
  Fragengenerierung wählen. Der RAG-Schritt braucht Vektoren (Premium); die
  Bibliotheksantwort wird dafür für das Seed-Dokument gepatcht.
- **Echter Import (opt-in)** - mit `E2E_GIT_REAL_IMPORT=1` wird `README.md` aus
  `octocat/Spoon-Knife` über die ungemockten Endpunkte und den Celery-Worker
  importiert (Netzzugang zu github.com nötig).
- Voraussetzungen: Backend mit `E2E_TEST_LOGIN=true` und
  `RATE_LIMIT_ENABLED=false`, RabbitMQ plus Celery-Worker (Uploads und Import
  laufen asynchron), geseedeter E2E-User.
- Wegwerf-Stack auf anderen Ports: `E2E_BASE_URL` (Frontend) und `E2E_API_URL`
  (Backend) setzen, Backend mit passendem `CORS_ORIGINS` starten.
- **CI**: bewusst (noch) nicht aufgenommen. Der Job `e2e-smoke` hat weder
  RabbitMQ noch Worker; der Test bräuchte beides. Empfehlung: bei Bedarf als
  eigenes Ticket Broker und Worker im Job ergänzen und nur den gemockten Test
  laufen lassen; der echte Import bleibt opt-in (Netz, Drittsystem).

### 🔜 Geplante Tests

- Document Upload & Management
- RAG Exam Creation
- Admin Features

## Debugging

### Test-Artefakte

Bei fehlgeschlagenen Tests werden automatisch erstellt:

- **Screenshots** - `test-results/screenshots/`
- **Videos** - `test-results/videos/`
- **Traces** - `test-results/traces/` (öffnen mit `npx playwright show-trace`)

### Trace Viewer

```bash
npx playwright show-trace test-results/traces/trace.zip
```

### Browser-Logs

```bash
npx playwright test --headed --debug
```

## CI/CD Integration

### GitHub Actions

Im öffentlichen Mirror-Repo (`talent-factory/examcraft`, siehe
`core/.github/workflows/ci.yml`) sind die E2E-Tests aktuell **nicht** Teil der
CI (Scope dort: Backend-/Frontend-Tests, Docker-Build-Test, Security-Scan).
Im privaten Monorepo läuft die auth-freie Smoke-Suite bereits im Job
`e2e-smoke` (`.github/workflows/ci.yml`, Root). Ein eigener E2E-Job liesse
sich im öffentlichen Repo nach diesem Muster ergänzen:

```yaml
- name: Run E2E Tests
  run: |
    cd frontend
    bun install --frozen-lockfile
    npx playwright install --with-deps
    bun run test:e2e
```

## Best Practices

### 1. Test-Isolation

Jeder Test sollte unabhängig sein:
- Eigene Test-Daten erstellen
- Cleanup nach jedem Test
- Keine Abhängigkeiten zwischen Tests

### 2. Selektoren

Bevorzuge stabile Selektoren:
- ✅ `data-testid` Attribute
- ✅ `role` und `aria-label`
- ❌ CSS-Klassen (ändern sich oft)
- ❌ Text-Content (i18n-problematisch)

### 3. Waits

Verwende explizite Waits:
```typescript
await expect(page.locator('text=Success')).toBeVisible({ timeout: 10000 });
```

### 4. Error Handling

Teste auch Fehler-Szenarien:
```typescript
test('should show error on invalid input', async ({ page }) => {
  // ...
  await expect(page.locator('text=Error')).toBeVisible();
});
```

## Troubleshooting

### Problem: "Browser not found"

```bash
npx playwright install chromium
```

### Problem: "Connection refused"

Stelle sicher, dass Frontend läuft:
```bash
bun start
```

### Problem: "Test timeout"

Erhöhe Timeout in `playwright.config.ts`:
```typescript
timeout: 60 * 1000, // 60 Sekunden
```

## Weitere Ressourcen

- [Playwright Dokumentation](https://playwright.dev/)
- [Best Practices](https://playwright.dev/docs/best-practices)
- [Debugging Guide](https://playwright.dev/docs/debug)
- [CI/CD Integration](https://playwright.dev/docs/ci)

## Kontakt

Bei Fragen zu den Tests:
- **Team**: Talent Factory
- **Projekt**: ExamCraft AI (TF-148)
- **Dokumentation**: `docs/browser-compatibility.md`
