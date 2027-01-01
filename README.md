# Task Organizer `v3.3` — Multi-Device Planner

Lekki planer działający jednocześnie na:
- **PC domowym i laptopie służbowym** (Windows, bezramkowy widżet `PySide6` *always on top*, kwadratowe checkboxy, edycja dwuklikiem, obsługa monitorów / KVM, tray, auto-update z GitHub Releases),
- **Androidzie — POCO F8 Ultra** (dotykowa aplikacja **PWA** na GitHub Pages z widokiem **`EPAM` + `PRIV` obok siebie** oraz osobnymi zakładkami **`DEV`**, **`WISH`** i **`Historia`**),
- **Powiadomieniach push** (`ntfy.sh` + aplikacja `ntfy` z Google Play oparta o FCM, niezawodna na HyperOS) — domyślnie o **`09:05`** i **`21:05`** (`Europe/Warsaw`, edytowalne z poziomu Ustawień aplikacji).

Zero własnego serwera, zero Termuxa, zero ręcznego wysyłania `.exe` między PC a laptopem.

---

## Architektura

```text
  PC (Windows .exe) ──┐
  Laptop (.exe)     ──┼──► Prywatny GitHub Gist (tasks.json, merge LWW + tombstones)
  Android (PWA)     ──┤         │
                      │         └──► GitHub Actions cron (notify.yml) ──► ntfy.sh ──► POCO F8 Ultra
                      └──► GitHub Issues (przycisk „→ Issue” z notatek DEV)

  Push na main / tag v* ──► GitHub Actions (build-release.yml, windows-latest)
                              └──► GitHub Releases (TaskOrganizer.exe)
  Push web/ na main     ──► GitHub Actions (deploy-pages.yml)
                              └──► GitHub Pages (mobilna PWA)
```

Kluczowe decyzje projektowe:
- **3-device merge bez konfliktów**: każdy element (`task`, `dev_note`, `wish_item`) ma `updated_at` i `deleted_at` (*tombstone*), dzięki czemu zmiany z telefonu offline nie nadpisują zadań dodanych wcześniej na PC/laptopie.
- **Brak dubli i obsługa DST (zima/lato)**: `notify.yml` odpala się co pół godziny w mniej obciążonych minutach (`:11` i `:41` UTC), a `notifier/notify.py` sprawdza lokalny czas (`Europe/Warsaw`) z oknem `120 min` i zapisuje wysłane sloty (`last_sent_slots`) w Giście.
- **Polskie znaki bez błędów**: `notify.py` wysyła JSON UTF-8 na główny endpoint `https://ntfy.sh/` zamiast nagłówków HTTP (które potrafią się wywrócić na `ą, ć, ę, ł...`).
- **Tylko zadania z dzwonkiem `🔔` (`remind: true`)**: powiadomienia dostajesz dla zadań z `deadline <= dziś` lub bez terminu, które mają włączony dzwonek. Wieczorny slot `21:05` milczy, jeśli wszystko oznaczone zostało już zrobione.
- **Zadania powtarzalne**: w edycji zadania (dwuklik na desktopie lub dotknięcie zadania na telefonie) możesz ustawić `Powtarzanie`: co miesiąc wybranego dnia (np. `14.`), ostatni dzień miesiąca, co tydzień, co 2 tygodnie, co `N` tygodni albo co `N` dni.

---

## Jednorazowa konfiguracja (ok. 5 minut)

### 1. Prywatny GitHub Gist i token PAT
1. Wejdź na [gist.github.com](https://gist.github.com/) i utwórz **Secret gist** z plikiem o nazwie `tasks.json` i zawartością `{}`. Skopiuj `gist_id` z adresu URL.
2. Wygeneruj GitHub PAT (`Settings → Developer settings → Personal access tokens`) z uprawnieniami:
   - **Gists**: Read & Write
   - **Issues**: Read & Write (opcjonalnie, do przycisku `→ Issue` w zakładce `DEV`)

### 2. GitHub Pages (aplikacja na telefon)
1. W repozytorium otwórz **Settings → Pages**.
2. W **Build and deployment → Source** wybierz **GitHub Actions**.
3. Po uruchomieniu workflow `Deploy Mobile PWA to GitHub Pages` aplikacja będzie dostępna pod adresem:
   `https://<twój-nick>.github.io/multi-device-planner/`

### 3. Powiadomienia push (`ntfy.sh` + GitHub Secrets)
1. Na **POCO F8 Ultra** zainstaluj oficjalną aplikację **ntfy** z Google Play (korzysta z FCM, więc nie wymaga walki z ubijaniem procesów w HyperOS).
2. Wymyśl unikalną nazwę tematu (np. `zadania-poco-9f4k2x`) i zasubskrybuj ją w aplikacji `ntfy`.
3. W repozytorium na GitHubie przejdź do **Settings → Secrets and variables → Actions → New repository secret** i dodaj 3 sekrety:
   - `GIST_TOKEN` — Twój PAT z uprawnieniem `gist`
   - `GIST_ID` — ID prywatnego Gista
   - `NTFY_TOPIC` — dokładnie ta sama nazwa tematu, co w aplikacji `ntfy`
   - *(opcjonalnie)* `NTFY_SERVER` — domyślnie `https://ntfy.sh`
4. Aby przetestować od razu: **Actions → Daily ntfy Reminders → Run workflow** (zaznaczone `force_send`).

### 4. POCO F8 Ultra — instalacja PWA
1. Otwórz adres GitHub Pages w Chrome na telefonie.
2. Kliknij `⋮` → **Dodaj do ekranu głównego** (zainstaluje się jako pełnoekranowa ikona „Zadania”).
3. Wejdź w ikonę koła zębatego `⚙` (Ustawienia), wpisz `GitHub PAT`, `Gist ID`, `Repo` i kliknij **Zapisz i synchronizuj**.

### 5. PC i laptop służbowy — gotowy `.exe`
1. Po uruchomieniu workflow `Build & Release Windows EXE` pobierz `TaskOrganizer.exe` z zakładki **Releases**.
2. Uruchom go w docelowym folderze (obok utworzy lub odczyta `config.json` — możesz też skopiować `config.example.json` albo po prostu wpisać dane przez `⚙ Ustawienia`).
3. W menu ikony w zasobniku (tray) znajdziesz:
   - **Uruchamiaj z Windows** (tworzy/usuwa skrót `.lnk` w `shell:startup` — bezpieczne dla laptopów służbowych),
   - **Sprawdź aktualizacje** (sprawdza najnowszy Release i podmienia `.exe`).

> **Nigdy nie commituj pliku `config.json`** — jest w `.gitignore`.

---

## Rekonfiguracja godzin powiadomień

Domyślne godziny to **`09:05`** i **`21:05`** (`Europe/Warsaw`).
- Możesz zmienić godziny w oknie **Ustawienia** na PC lub w telefonie (zapisują się w Giście w `settings.remind_hours`).
- Harmonogram w `.github/workflows/notify.yml` sprawdza powiadomienia co 30 minut (`cron: "11,41 * * * *"`), więc działa dla dowolnych godzin bez zmian w YAML.

---

## Komendy w pasku poleceń (desktop + PWA)

| Komenda | Alias(y) | Działanie |
| --- | --- | --- |
| `+e <treść> [@termin] [!]` | — | Dodaje zadanie do `EPAM` (`!` włącza push `ntfy`) |
| `+p <treść> [@termin] [!]` | `+`, `dodaj` | Dodaje zadanie do `PRIV` |
| `+d <treść>` | `dev+` | Dodaje notatkę rozwojową do `DEV` |
| `+w <treść>` | `wish+` | Dodaje marzenie do listy `WISH` |
| `ok <nr>` (lub `<nr> ok`) | `done`, `zrobione` | Przekreśla / cofa ukończenie |
| `przyp <nr>` (lub `<nr> przyp`) | `remind`, `bell`, `dzwonek` | Włącza / wyłącza przypomnienie push dla zadania |
| `prio <nr1> <nr2>` | `zamien`, `swap` | Zamienia dwa aktywne zadania miejscami |
| `up <nr>` / `down <nr>` | `gora`/`góra`, `dol`/`dół` | Przesuwa w obrębie sekcji |
| `termin <nr> <@termin\|brak>` | — | Zmienia lub usuwa termin |
| `edytuj <nr> <treść> [@termin] [!]` | — | Edytuje zadanie (desktop; także dwuklik na tekst) |
| `przenies <nr> <epam\|priv\|dev>` | `przenieś`, `mv` | Przenosi między listami lub do `DEV` (desktop) |
| `usun <nr>` (lub `<nr> usun`) | `usuń`, `del` | Usuwa zadanie (tombstone) |
| `dev` / `wish` / `log` / `lista` / `ustawienia` / `pomoc` | — | Przełączanie widoków |
| `szukaj <tekst>` | `find` | Filtruje Historię (desktop) |
| `przywroc <nr>` | `przywróć`, `restore` | Przywraca zadanie z Historii |

Obsługiwane terminy: `@dzis`/`@dziś`, `@jutro`, `@pn`–`@nd`, `@DD.MM`, `@YYYY-MM-DD`. Adresy e-mail (np. `jan@firma.pl`) nie są traktowane jako termin.

---

## Rozwój lokalny i testy

```bash
# Testy Pythona (parser, 3-device merge, Gist/Issues, DST/ntfy — bez zewnętrznych pakietów)
python3 -m unittest discover -s tests -v

# Testy zgodności PWA (Node.js)
node --test tests/test_web_parser.mjs
```

Lokalny build `.exe` na Windows (opcjonalny — GitHub Actions robi to automatycznie):
```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\desktop\build.ps1
```
