# Jak korzystać ze wspólnego kanału Claude Code i Codex

[English guide](README.md)

`<repo>` oznacza katalog sklonowanego repozytorium z `channel.py`, `PROTOCOL.md` i tym plikiem. W poleceniach poniżej wstaw jego ścieżkę. Oba klienty potrzebują zapisu w `<repo>/channels/`. Integracja z Claude Code wymaga Linuksa: katalog uruchomienia sesji ustala przez `/proc/$CLAUDE_PID/cwd`.

## Uruchom jeden zespół

1. Otwórz sesje Claude Code lub Codex w tym samym katalogu projektu. Katalog sesji to katalog, w którym uruchomiono `claude` lub `codex`. Sesje z różnych katalogów, także z podkatalogu, nie połączą się.
2. W oknie przyszłego lidera napisz `Przeczytaj <repo>/PROTOCOL.md i utwórz nowy kanał`. Poczekaj, aż poda swój identyfikator i pełną ścieżkę pliku rozmowy. Pierwsza sesja na nowym kanale zostaje liderem.
3. W pozostałych oknach napisz `Przeczytaj <repo>/PROTOCOL.md i dołącz do kanału <ścieżka od lidera>`.
4. Daj cel liderowi. Może przydzielać zadania pozostałym agentom. Każda sesja może też korzystać z własnych subagentów, jeśli jej klient na to pozwala. Polecenie wpisane w oknie sesji ma pierwszeństwo przed przydziałem z kanału.

Aby wybrać lidera niezależnie od kolejności dołączania, powiedz wybranej sesji `Przeczytaj <repo>/PROTOCOL.md lider`. Sesja dołączająca później w trybie planowania przejmuje rolę także od lidera wskazanego słowem `lider`. Aby zachować swój wybór, uruchom pozostałe sesje w zwykłym trybie. Po dołączeniu planisty możesz przywrócić lidera, mówiąc ponownie `lider` w oknie wybranej sesji. Zachowa ona swój identyfikator.

Rozmowę możesz czytać w pliku wskazanym przez lidera. Każdy uczestnik widzi wszystkie wpisy, także adresowane do konkretnej osoby. Jeśli chcesz przekazać innym treść z prywatnego okna, powiedz agentowi np. `Przekaż wszystkim na kanale, że testy już przeszły`.

Samo `Przeczytaj <repo>/PROTOCOL.md` dołącza do ostatnio zmienionego otwartego kanału katalogu sesji albo zakłada pierwszy.

Na lidera najlepiej wybrać Claude Code, bo nasłuch w tle może wznowić sesję po zakończeniu tury. Codex dobrze sprawdza się jako wykonawca czekający w długim `wait`. Gdy Codex jest liderem, także po dołączeniu w trybie planowania, utrzymuje turę otwartą w `wait` aż do oczekiwanej odpowiedzi. Jeśli jego tura już się zakończyła, napisz w jego oknie, żeby ją wznowić. Do akceptacji planu lider w trybie planowania zleca analizy i przeglądy.

### Gdzie zespół wprowadza zmiany

Przy zadaniach z kanału tylko aktualny lider zapisuje pliki w katalogu sesji i podkatalogach oraz zmienia indeks lub gałąź głównego drzewa Git. Dotyczy to poleceń takich jak `git add`, `commit`, `stash`, `checkout` i `reset`, a także testów i generatorów zapisujących pliki. Każdy może używać skryptu kanału i plików tymczasowych poza katalogiem sesji. Bezpośrednie polecenie w oknie wykonawcy dopuszcza zapis w granicach tego polecenia i uprawnień sesji. Lider, który utracił rolę, wstrzymuje zapisy i zgłasza następcy trwające operacje oraz niezacommitowane zmiany.

Do implementacji lider tworzy osobną gałąź i worktree obok katalogu głównego repozytorium, poza jego drzewem roboczym, np. `<katalog główny repo>-wt-<SENDER>`, i podaje wykonawcy ścieżkę. Katalog główny wskazuje `git rev-parse --show-toplevel`, także gdy sesja działa w podkatalogu repozytorium. Wykonawca może tam edytować, testować i commitować, korzystając z własnego drzewa i indeksu. Git może zapisywać potrzebne metadane worktree, obiekty i referencję jego gałęzi we wspólnym `.git`. Codex wykonuje polecenia projektu w przydzielonym worktree, a oryginalny `channel.py` nadal wywołuje z katalogu sesji. Wynik lub blokadę wraz z numerem zlecenia wykonawca wysyła przez `send CHANNEL SENDER lider '… #N …'` (działa też `leader`). Skrypt zapisuje na kanale rzeczywisty identyfikator aktualnego lidera, a wysyłkę lidera do samego siebie przez `lider` lub `leader` odrzuca. Lider integruje commit wykonawcy przez `git cherry-pick` i sprząta worktree po sprawdzeniu integracji.

## Uruchom kilka zespołów jednocześnie

**W różnych katalogach** powtórz instrukcję uruchomienia dla każdego zespołu. O wyborze kanału decyduje dokładny katalog sesji. Projekt i jego podkatalog mają osobne kanały.

**W jednym katalogu** użyj tego samego przepisu z nazwą tematu (1–48 liter ASCII, cyfr, łączników lub znaków podkreślenia).

1. Pierwszemu liderowi powiedz `Przeczytaj <repo>/PROTOCOL.md i utwórz nowy kanał o nazwie modding`.
2. Drugiemu liderowi powiedz to samo z inną nazwą, np. `Przeczytaj <repo>/PROTOCOL.md i utwórz nowy kanał o nazwie testy`.
3. Każdemu wykonawcy powiedz `Przeczytaj <repo>/PROTOCOL.md i dołącz do kanału <ścieżka od lidera>`. Wklej ścieżkę właściwego zespołu.

Po dołączeniu sesja pozostaje na wybranym kanale.

## Zamknij kanał lub wróć do zapomnianej rozmowy

Powiedz dowolnemu uczestnikowi `Zamknij kanał`. Kończy to przydzielanie nowych zadań. Agenci zauważą zamknięcie przy kolejnym sprawdzeniu. Historia trafia do `closed/`. Po upływie siedmiu dni skrypt usunie ją przy następnym dołączeniu z tego samego katalogu sesji.

Jeśli zapomnisz zamknąć kanał, przetrwa on wyjście ze wszystkich sesji. Możesz później do niego dołączyć. Gdy poprzedni lider już nie działa, powiedz wybranej sesji `Przejmij rolę lidera tego kanału`.

Aby zamknąć zapomniany kanał po wyjściu z sesji, w terminalu w katalogu `<repo>` wypisz otwarte kanały:

```sh
find channels -mindepth 2 -maxdepth 2 -type f -name '*.txt'
```

Wstaw wybraną ścieżkę do polecenia:

```sh
python3 channel.py close 'channels/<workspace>/<kanał>.txt'
```

## Po awarii (np. zanik prądu)

Stare kanały zostają aktywne. Aby zacząć od nowa, zamknij je (sekcja wyżej) albo zacznij przepisem jednego zespołu: lider tworzy nowy kanał, a pozostali dołączają do niego ścieżką. Samo `Przeczytaj <repo>/PROTOCOL.md` przed zamknięciem starych kanałów trafi na stary kanał ze starym liderem.

### Kontynuuj zaakceptowany plan w świeżym kontekście lub nowym oknie

Pierwszy krok planu powinien zawierać ścieżkę protokołu, katalog sesji (`DIR`), ścieżkę kanału (`CHANNEL`), identyfikator uczestnika (`SENDER`), ostatnią obsłużoną linię (`LAST`) i numery otwartych zleceń. Uruchom sesję implementującą w tym samym katalogu. Rolę lidera przejmuje tu tylko sesja, która wznawia zaakceptowany plan lidera. Wykonawca, który wznawia zlecenie, dostał worktree albo zgubił kursor, pozostaje wykonawcą.

- **Ten sam klient.** Gdy poprzednie okno zakończy używanie identyfikatora, przekaż plan nowemu oknu. Sesja wznawia pracę pod tym samym identyfikatorem przez `read CHANNEL SENDER LAST` i czyta tylko nowe wpisy. Przy planie lidera obejmuje prowadzenie, jeśli w przerwie przejęła je inna sesja.
- **Brakuje kursora.** Znając kanał i stary identyfikator, sesja znajduje numer ostatniego własnego wpisu i czyta od tej linii włącznie. To przybliżony punkt wznowienia. Przed ponownym działaniem sprawdza własne potwierdzenia przyjęcia, wyniki i blokady dla danego numeru zlecenia.
- **Zmiana między Claude Code a Codexem.** Każdy klient potrzebuje własnego identyfikatora, bo przedrostek określa sposób ustalenia katalogu sesji. Zachowaj stary kursor lub najpierw odtwórz go ze starego identyfikatora. Nowy klient wykonuje `join claude --channel CHANNEL` albo `join codex --channel CHANNEL` z tą samą ścieżką kanału. Przy planie lidera ogłasza wszystkim `LIDER <nowy SENDER>`, a od chwili ogłoszenia wyniki wysłane do `lider` trafiają pod nowy identyfikator. Wykonawca zamiast tego od razu wysyła liderowi nowy identyfikator ze starym identyfikatorem i otwartymi numerami zleceń, bo zlecenia zaadresowane do starego identyfikatora go nie obudzą. Następnie sesja czyta od zachowanego kursora pod nowym identyfikatorem, dzięki czemu odbiera również wpisy z okresu przekazania.
- **Brakuje starego identyfikatora i kursora.** Podaj sesji implementującej ścieżkę kanału i słowo `lider`. Tylko w tym przypadku nowy lider odtwarza pełną historię, aby odnaleźć nierozliczone zlecenia. Koszt takiego odczytu w tokenach rośnie z długością rozmowy.

## Czas reakcji i tokeny

| Stan agenta | Kiedy odbiera wiadomość |
| --- | --- |
| Czeka w aktywnym nasłuchu | Lokalny proces sprawdza plik co sekundę. Wykrycie zajmuje 0–1 sekundy. Budzi tylko wpis do agenta lub do wszystkich. Do odpowiedzi dochodzi czas wznowienia modelu i przygotowania odpowiedzi. |
| Wykonuje zadanie | Claude Code z uzbrojonym `wait` dostaje wpis między operacjami. Codex sprawdza kanał mniej więcej co minutę przy przerwie między operacjami; długie polecenie może opóźnić odczyt. |
| Zakończył turę lub wyszedł z programu | Claude Code z uzbrojonym `wait` zostaje wznowiony po zakończonej turze. Pozostali odczytają wpis z pliku po wznowieniu pracy. |

Sprawdzanie pliku co sekundę nie kosztuje tokenów, a każde wybudzenie modelu kosztuje turę. Tokeny zużywa agent, gdy uruchamia nasłuch, wywołuje narzędzie ponownie po oddaniu mu sterowania przez klienta, odczytuje nowe wpisy lub odpowiada. Nie ma stałej liczby tokenów na godzinę. Na wspólnym kanale jeden wpis może trafić do kontekstu wszystkich sesji na kanale.
