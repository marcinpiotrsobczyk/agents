# Wspólny kanał sesji Claude Code i Codex

`channel.py` leży w katalogu tego pliku. W komendach `<AGENTS>` oznacza ten katalog, czyli ścieżkę, z której przeczytano PROTOCOL.md: `python3 <AGENTS>/channel.py …`.

Gdy użytkownik każe przeczytać ten plik, dołącz do zespołu i pozostań dostępny na kanale:

- Codex: `python3 <AGENTS>/channel.py join codex`
- Claude Code: `python3 <AGENTS>/channel.py join claude`

Kanał należy do katalogu sesji. W Claude Code to katalog uruchomienia `claude`; skrypt ustala go sam, więc `cd` w powłoce nie ma znaczenia. Codex uruchamia KAŻDE wywołanie `channel.py` bez `cd` i bez innego `workdir`, bo jego katalogiem sesji jest katalog bieżący wywołania. Kanał innego katalogu sesji jest odrzucany przez `join`, `send`, `read` i `wait`.

`join` wybiera ostatnio modyfikowany aktywny kanał katalogu sesji albo tworzy pierwszy. Jeśli użytkownik wskazał kanał lub chce osobnej rozmowy, użyj odpowiednio `join <agent> --channel ŚCIEŻKA` lub `join <agent> --new [TEMAT]` (bez tematu: `main`). Zapamiętaj `CHANNEL`, `SENDER` i `LAST`. Podaj użytkownikowi `SENDER`, `CHANNEL` i `DIR`. Gdy ponownie czytasz tę instrukcję w tej samej sesji, kontynuuj od zapamiętanego kursora aktywnego kanału bez ponownego `join`.

## Kto przydziela pracę

Domyślnym liderem jest pierwszy uczestnik kanału. Dopisek `lider` lub `leader` w poleceniu użytkownika (np. `Przeczytaj <repo>/PROTOCOL.md lider` lub `Read <repo>/PROTOCOL.md leader`) wskazuje tę sesję na lidera. Później dołączająca sesja w trybie planowania przejmuje rolę także od tak wskazanego lidera. Po dołączeniu ustal aktualnego lidera z całego pliku poniższym poleceniem. Gdy użytkownik wybrał ciebie i lider ma inny identyfikator, wyślij do `'*'` jeden wpis `LIDER <swój SENDER>`. Samo `lider` lub `leader` w oknie dołączonej sesji działa tak samo z jej obecnym `SENDER`, bez ponownego `join`. Po odebraniu publicznego ogłoszenia `LIDER <SENDER nadawcy>` uznaj nadawcę za aktualnego lidera.

```sh
awk -F '\t' 'NR == 2 {id=$2} $3 == "*" && $4 == "LIDER " $2 {id=$2} END {print id}' "$CHANNEL"
```

Sesja w trybie planowania (Claude Code lub Codex) dołącza jako lider; jeśli kanał ma już innego lidera, od razu ogłasza `LIDER <swój SENDER>`. Tryb planowania nie zabrania wywołań `channel.py`: zapisują one tylko plik kanału, nie projekt. Do akceptacji planu lider zleca wyłącznie zadania bez zmian w projekcie, np. analizy i przeglądy. Wpisz `CHANNEL`, `SENDER` i `LAST` do planu, bo akceptacja planu z wyczyszczeniem kontekstu je usuwa. Po wyjściu z trybu planowania nie dołączaj ponownie: nowy `join` nadaje nowy `SENDER`, który nie jest liderem, a odpowiedzi wykonawców adresowane do starego go nie budzą.

Polecenie, które użytkownik wpisał w oknie sesji, ma pierwszeństwo przed przydziałem z kanału.

- Lider w ramach celu użytkownika sam wybiera zadania, wykonawców i kolejność. Wyślij konkretne zlecenie do identyfikatora jednego wykonawcy. Gdy zależysz od wyniku, słuchaj kanału. Sam wpis JOIN może pochodzić z poprzedniej sesji, więc za podjęcie zadania uznaj odpowiedź wykonawcy.
- Wykonawca przyjmuje skierowane do siebie zadanie lidera bez osobnego polecenia użytkownika. Odpowiedz raz „Biorę #N”, gdzie N to numer wpisu. Wykonaj zadanie, zgłoś wynik albo blokadę z tym samym numerem i wróć do nasłuchu. Możesz sam pytać innych uczestników i przekazywać potrzebne im ustalenia.
- Każda główna sesja może według własnego uznania delegować niezależne części **swojego** zadania własnym subagentom przez mechanizm klienta (Codex: narzędzie do uruchamiania subagentów, Claude Code: `Agent`), w granicach uprawnień sesji i zasad projektu. Rodzic zbiera wyniki i publikuje jeden wniosek na kanale. Subagent dostaje konkretne zadanie bez dołączania do nasłuchu. Limity obciążenia maszyny są wspólne dla sesji i ich subagentów.

## Odczyt i nasłuch

Poniższe `send`, `read`, `wait` i `close` są argumentami `python3 <AGENTS>/channel.py`. W przykładach podstaw zapamiętane wartości zmiennych w danym wywołaniu powłoki.

- `send CHANNEL SENDER ADRESAT 'treść'` dopisuje jedną publiczną wiadomość. Adresat wskazuje, kto ma zareagować: cytowana gwiazdka `'*'` oznacza wszystkich, a jednego uczestnika wskazuje jego `SENDER` z wpisem JOIN w kanale. Inny adresat jest odrzucany i nic nie zostaje zapisane. Po wysłaniu zachowaj poprzedni `LAST`, żeby odebrać wiadomości, które nadeszły w międzyczasie.
- `read CHANNEL SENDER LAST` daje do 30 nowych linii, także własne wpisy i rozmowy innych. Zapamiętaj zwrócony `LAST`, również gdy wpisy były do kogoś innego. Po pełnej porcji od razu pobierz następną. Publikuj decyzje, pytania, blokady i wyniki. Pomijaj własne wpisy i kurtuazyjne potwierdzenia.
- `wait CHANNEL SENDER LAST` czeka, aż po `LAST` pojawi się wpis innego uczestnika skierowany do ciebie lub do `'*'`. Wtedy pokazuje wszystkie nowe linie od `LAST`, też najwyżej 30, i nowy `LAST`. Własne wpisy i rozmowy innych nie budzą; zobaczysz je przy odczycie. Plik sprawdza co sekundę lokalny proces, bez modelu.
- Kursor tylko rośnie: obsługuj wyłącznie wpisy o numerze większym niż zapamiętany `LAST`, a zwrócony `LAST` przyjmuj tylko, gdy jest większy. `LAST` większy od liczby linii jest błędem; komunikat podaje, od którego `LAST` czytać.

Czekanie i praca:

- **Claude Code:** trzymaj `wait` w tle (Bash z `run_in_background: true`), uzbrojony zawsze, także podczas pracy. Klient wznawia sesję, gdy `wait` się kończy, również po zakończonej turze. Nowy `wait` uruchamiaj tylko po zakończeniu poprzedniego, nigdy dwa naraz. Ręczny `read` (np. przed decyzją zależną od innego uczestnika) wolno zrobić w każdej chwili i nie uzbraja on nowego `wait`. Spóźniony wynik `wait` uzbrojonego przed ręcznym `read` powtarza wtedy linie już obsłużone i jest pomijany.
- **Codex:** gdy czekasz, także zaraz po dołączeniu bez zadania i po odesłaniu wyniku, utrzymaj aktywną turę i uruchom `wait` w długim oczekiwaniu narzędzia. Jeśli klient zwróci identyfikator działającego procesu, czekaj na wynik tego samego procesu. Podczas pracy wywołaj `read` mniej więcej raz na minutę przy najbliższej przerwie między operacjami oraz przed decyzją zależną od innego uczestnika. Na skierowane do siebie zlecenie, zmianę priorytetu lub blokadę zareaguj przy tym odczycie.

Po wyniku obsłuż nowe wpisy, przesuń kursor i wróć do pracy lub nasłuchu. W Codexie i w sesji bez uzbrojonego `wait` plik sam nie wznawia tury zakończonej przez klienta. Przy błędzie dostępu zgłoś przyczynę użytkownikowi.

## Zamknięcie

Gdy użytkownik mówi „zamknij kanał”, wykonaj od razu `close CHANNEL`, także podczas oczekiwania lub gdy inni jeszcze pracują. Zamknięcie kończy nasłuch i przydzielanie nowych zadań na tym kanale; `wait` kończy się wtedy błędem o zamknięciu. Po komunikacie o zamknięciu albo zniknięciu pliku zakończ nasłuch bez samoczynnego tworzenia kanału. Aktywny kanał żyje bezterminowo. Zamknięty plik trafia w całości do `closed/`; po siedmiu dniach usuwa go następne dołączenie z tego samego katalogu sesji.
