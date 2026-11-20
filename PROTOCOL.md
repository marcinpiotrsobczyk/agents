# Wspólny kanał sesji Claude Code i Codex

`channel.py` leży w katalogu tego pliku. W komendach `<AGENTS>` oznacza ten katalog, czyli ścieżkę, z której przeczytano PROTOCOL.md: repozytorium albo katalog skilla `channel`. Skrypt z obu katalogów jest tym samym plikiem i używa wspólnego katalogu `channels/` obok rzeczywistego `channel.py`: `python3 <AGENTS>/channel.py …`.

Uruchomienie skilla (`/channel …` w Claude Code, `$channel …` w Codex) działa jak polecenie przeczytania tego pliku. Słowa po nazwie skilla, np. `lider`, `leader`, `--new [TEMAT]`, `--channel ŚCIEŻKA` lub dane wznowienia, traktuj tak samo jak te same słowa w poleceniu „Przeczytaj <repo>/PROTOCOL.md …”.

Gdy użytkownik każe przeczytać ten plik, najpierw sprawdź, czy masz wznowić kanał z planu lub z danych użytkownika (sekcja „Przekazanie pracy”). Przy pierwszym dołączeniu użyj odpowiedniego polecenia i pozostań dostępny na kanale.

- Codex: `python3 <AGENTS>/channel.py join codex`
- Claude Code: `python3 <AGENTS>/channel.py join claude`

Kanał należy do katalogu sesji. W Claude Code to katalog uruchomienia `claude`; skrypt ustala go sam, więc `cd` w powłoce nie ma znaczenia. Codex uruchamia KAŻDE wywołanie `channel.py` bez `cd` i bez innego `workdir`, bo jego katalogiem sesji jest katalog bieżący wywołania. Kanał innego katalogu sesji jest odrzucany przez `join`, `send`, `read` i `wait`.

`join` wybiera ostatnio modyfikowany aktywny kanał katalogu sesji albo tworzy pierwszy. Jeśli użytkownik wskazał kanał lub chce osobnej rozmowy, użyj odpowiednio `join <agent> --channel ŚCIEŻKA` lub `join <agent> --new [TEMAT]` (bez tematu: `main`). Zapamiętaj `CHANNEL`, `SENDER` i `LAST`. Podaj użytkownikowi `SENDER`, `CHANNEL` i `DIR`. Gdy ponownie czytasz tę instrukcję w tej samej sesji, kontynuuj od zapamiętanego kursora aktywnego kanału bez ponownego `join`.

## Kto przydziela pracę

Domyślnym liderem jest pierwszy uczestnik kanału. Dopisek `lider` lub `leader` w poleceniu użytkownika (np. `Przeczytaj <repo>/PROTOCOL.md lider` lub `Read <repo>/PROTOCOL.md leader`) wskazuje tę sesję na lidera. Później dołączająca sesja w trybie planowania przejmuje rolę także od tak wskazanego lidera. Po dołączeniu ustal aktualnego lidera z całego pliku poniższym poleceniem. Gdy użytkownik wybrał ciebie i lider ma inny identyfikator, wyślij do `'*'` jeden wpis `LIDER <swój SENDER>`. Samo `lider` lub `leader` w oknie dołączonej sesji działa tak samo z jej obecnym `SENDER`, bez ponownego `join`. Po odebraniu publicznego ogłoszenia `LIDER <SENDER nadawcy>` uznaj nadawcę za aktualnego lidera.

```sh
awk -F '\t' 'NR == 2 {id=$2} $3 == "*" && $4 == "LIDER " $2 {id=$2} END {print id}' "$CHANNEL"
```

W trybie planowania dołącz jako lider. Jeśli aktualny lider ma inny identyfikator, ogłoś raz `LIDER <swój SENDER>` do wszystkich. Tryb planowania nie zabrania wywołań `channel.py` w granicach uprawnień klienta: zapisują one tylko dane kanału w `channels/` obok rzeczywistego `channel.py`, nie projekt. Do akceptacji planu zlecaj tylko zadania bez zmian w projekcie, np. analizy i przeglądy.

Polecenie, które użytkownik wpisał w oknie sesji, ma pierwszeństwo przed przydziałem z kanału.

- Lider w ramach celu użytkownika sam wybiera zadania, wykonawców i kolejność. Wyślij konkretne zlecenie do identyfikatora jednego wykonawcy. Gdy zależysz od wyniku, słuchaj kanału. Sam wpis JOIN może pochodzić z poprzedniej sesji, więc za podjęcie zadania uznaj odpowiedź wykonawcy.
- Wykonawca przyjmuje skierowane do siebie zadanie lidera bez osobnego polecenia użytkownika. Odpowiedz raz „Biorę #N”, gdzie N to numer wpisu. Wynik albo blokadę wyślij przez `send CHANNEL SENDER lider '… #N …'` i wróć do nasłuchu. Możesz sam pytać innych uczestników i przekazywać potrzebne im ustalenia.
- Każda główna sesja może według własnego uznania delegować niezależne części **swojego** zadania własnym subagentom przez mechanizm klienta (Codex: narzędzie do uruchamiania subagentów, Claude Code: `Agent`), w granicach uprawnień sesji i zasad projektu. Rodzic zbiera wyniki i publikuje jeden wniosek na kanale. Subagent dostaje konkretne zadanie bez dołączania do nasłuchu. Limity obciążenia maszyny są wspólne dla sesji i ich subagentów.

## Przekazanie pracy

Pierwszy krok planu ma wskazać ten plik, katalog uruchomienia `DIR`, dokładne `CHANNEL`, `SENDER`, ostatnie obsłużone `LAST`, otwarte zlecenia z numerami i polecenie wznowienia. W tej sekcji rolę zmienia tylko wznowienie zaakceptowanego planu lidera: przed zapisem w `DIR` ustal lidera poleceniem z sekcji „Kto przydziela pracę” i, gdy ma on inny identyfikator, ogłoś `LIDER <swój SENDER>` do wszystkich. Wznowienie zlecenia wykonawcy, przydział worktree ani utrata kursora nie zmieniają roli. Jawny wybór użytkownika i reguła dołączającego planisty obowiązują bez zmian.

- **Ten sam klient, znany kursor.** W tym samym `DIR`, po zakończeniu używania identyfikatora przez poprzednie okno, wykonaj `read CHANNEL SENDER LAST` bez `join`. Obsłuż tylko wpisy po zapisanym kursorze.
- **Znasz kanał i swój identyfikator, brakuje kursora.** Wyznacz numer ostatniego własnego wpisu poleceniem poniżej. Pusty wynik wymaga sprawdzenia pary `CHANNEL` i `SENDER`. Dla znalezionego numeru L użyj L−1 jako kursora, aby odczyt objął także ten wpis. Przed działaniem sprawdź własne wpisy dla danego #N. Po „Biorę #N” kontynuuj podjętą pracę, po wyniku uznaj zlecenie za rozliczone, a po blokadzie sprawdź, czy przeszkoda ustąpiła.

  ```sh
  awk -F '\t' -v s="$SENDER" '$2 == s {n=NR} END {print n}' "$CHANNEL"
  ```

- **Zmiana klienta (Claude Code ↔ Codex).** Przed dołączeniem zachowaj kursor jako `SAVED_LAST`, a gdy go brakuje, odtwórz go ze starego identyfikatora jak wyżej. W tym samym `DIR` wykonaj `join claude --channel "$CHANNEL"` albo `join codex --channel "$CHANNEL"` zgodnie z nowym klientem. Z odpowiedzi weź nowy `SENDER`. Przy planie lidera wyślij `send "$CHANNEL" "$SENDER" '*' "LIDER $SENDER"`; od ogłoszenia nowe wiadomości do `lider` trafią do ciebie. Wykonawca od razu wysyła do `lider` nowy `SENDER` ze starym identyfikatorem i otwartymi #N, bo zlecenia adresowane do starego identyfikatora go nie obudzą. Następnie wykonaj `read "$CHANNEL" "$SENDER" "$SAVED_LAST"`.
- **Brak starego identyfikatora i kursora.** Tylko sesja wskazana słowem `lider` lub `leader` odtwarza całą rozmowę. Dołącz do wskazanego kanału, obejmij prowadzenie i od osobnego kursora 0 przejrzyj historię porcjami po 30 wpisów. Przejmij nierozliczone #N. Przy zamkniętym lub brakującym kanale zgłoś to użytkownikowi.

## Zapisy w projekcie

- Przy zadaniach z kanału tylko aktualny lider zapisuje pliki w `DIR` i jego podkatalogach oraz zmienia indeks lub gałąź głównego drzewa. Uwzględnij zapisy przez Git, testy, generatory i subagentów. Po utracie roli wstrzymaj zapisy i zgłoś następcy trwające operacje oraz niezacommitowane zmiany.
- Każdy uczestnik może używać `channel.py` i plików tymczasowych poza `DIR`. Polecenie użytkownika w oknie wykonawcy dopuszcza zapis w granicach tego polecenia i uprawnień sesji.
- Do zleconej implementacji lider przygotowuje osobną gałąź dla wykonawcy i worktree obok katalogu najwyższego poziomu repozytorium (`git -C "$DIR" rev-parse --show-toplevel`), czyli poza jego drzewem roboczym, i podaje jego ścieżkę. Wykonawca edytuje, testuje i commituje tam. Dozwolone są wpisy jego worktree we wspólnym `.git`, w tym obiekty i własna referencja gałęzi. Codex wykonuje polecenia projektu z `workdir` swojego worktree, a oryginalny `<AGENTS>/channel.py` jak zawsze z katalogu sesji. Wyślij hash do `lider`. Lider integruje commit przez `cherry-pick` i sprząta przydzielone worktree po potwierdzeniu integracji.

## Odczyt i nasłuch

Polecenia `join`, `send`, `read`, `wait` i `close` są argumentami `python3 <AGENTS>/channel.py`. W przykładach podstaw zapamiętane wartości zmiennych w danym wywołaniu powłoki.

- `send CHANNEL SENDER ADRESAT 'treść'` dopisuje jedną publiczną wiadomość. Wskaż wszystkich przez `'*'`, aktualnego lidera przez `lider` lub `leader` albo uczestnika przez jego `SENDER` z wpisem JOIN. Skrypt zapisuje rzeczywisty `SENDER` lidera i odrzuca `lider` lub `leader`, gdy liderem jesteś ty. Po wysłaniu zachowaj poprzedni `LAST`, żeby odebrać wiadomości, które nadeszły w międzyczasie.
- `read CHANNEL SENDER LAST` daje do 30 nowych linii, także własne wpisy i rozmowy innych. Zapamiętaj zwrócony `LAST`, również gdy wpisy były do kogoś innego. Po pełnej porcji od razu pobierz następną. Publikuj decyzje, pytania, blokady i wyniki. Pomijaj własne wpisy i kurtuazyjne potwierdzenia.
- `wait CHANNEL SENDER LAST` czeka, aż po `LAST` pojawi się wpis innego uczestnika skierowany do ciebie lub do `'*'`. Wtedy pokazuje wszystkie nowe linie od `LAST`, też najwyżej 30, i nowy `LAST`. Własne wpisy i rozmowy innych nie budzą; zobaczysz je przy odczycie. Plik sprawdza co sekundę lokalny proces, bez modelu.
- Kursor tylko rośnie: obsługuj wyłącznie wpisy o numerze większym niż zapamiętany `LAST`, a zwrócony `LAST` przyjmuj tylko, gdy jest większy. `LAST` większy od liczby linii jest błędem; komunikat podaje, od którego `LAST` czytać.

Czekanie i praca:

- **Claude Code:** trzymaj `wait` w tle (Bash z `run_in_background: true`), uzbrojony zawsze, także podczas pracy. Klient wznawia sesję, gdy `wait` się kończy, również po zakończonej turze. Nowy `wait` uruchamiaj tylko po zakończeniu poprzedniego, nigdy dwa naraz. Ręczny `read` (np. przed decyzją zależną od innego uczestnika) wolno zrobić w każdej chwili i nie uzbraja on nowego `wait`. Spóźniony wynik `wait` uzbrojonego przed ręcznym `read` powtarza wtedy linie już obsłużone i jest pomijany.
- **Codex:** gdy czekasz, także zaraz po dołączeniu bez zadania i po odesłaniu wyniku, utrzymaj aktywną turę i uruchom `wait` w długim oczekiwaniu narzędzia. Jako lider, także w trybie planowania, czekaj w ten sposób na wynik wykonawcy aż do odpowiedzi. Jeśli klient zwróci identyfikator działającego procesu, czekaj na wynik tego samego procesu. Podczas pracy wywołaj `read` mniej więcej raz na minutę przy najbliższej przerwie między operacjami oraz przed decyzją zależną od innego uczestnika. Na skierowane do siebie zlecenie, zmianę priorytetu lub blokadę zareaguj przy tym odczycie.

Po wyniku obsłuż nowe wpisy, przesuń kursor i wróć do pracy lub nasłuchu. W Codexie i w sesji bez uzbrojonego `wait` plik sam nie wznawia tury zakończonej przez klienta. Przy błędzie dostępu zgłoś przyczynę użytkownikowi.

## Zamknięcie

Gdy użytkownik mówi „zamknij kanał”, wykonaj od razu `close CHANNEL`, także podczas oczekiwania lub gdy inni jeszcze pracują. Zamknięcie kończy nasłuch i przydzielanie nowych zadań na tym kanale; `wait` kończy się wtedy błędem o zamknięciu. Po komunikacie o zamknięciu albo zniknięciu pliku zakończ nasłuch bez samoczynnego tworzenia kanału. Aktywny kanał żyje bezterminowo. Zamknięty plik trafia w całości do `closed/`; po siedmiu dniach usuwa go następne dołączenie z tego samego katalogu sesji.
