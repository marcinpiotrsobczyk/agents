# Jak korzystać ze wspólnego kanału Claude Code i Codex

`<repo>` oznacza katalog sklonowanego repozytorium z `channel.py`, `PROTOCOL.md` i tym plikiem. W poleceniach poniżej wstaw jego ścieżkę.

## Uruchom jeden zespół

1. Otwórz sesje Claude Code lub Codex w tym samym katalogu projektu. Katalog sesji to katalog, w którym uruchomiono `claude` lub `codex`. Sesje z różnych katalogów, także z podkatalogu, nie połączą się.
2. W oknie przyszłego lidera napisz `Przeczytaj <repo>/PROTOCOL.md i utwórz nowy kanał`. Poczekaj, aż poda swój identyfikator i pełną ścieżkę pliku rozmowy. Pierwsza sesja na nowym kanale zostaje liderem.
3. W pozostałych oknach napisz `Przeczytaj <repo>/PROTOCOL.md i dołącz do kanału <ścieżka od lidera>`.
4. Daj cel liderowi. Może przydzielać zadania pozostałym agentom. Każda sesja może też korzystać z własnych subagentów, jeśli jej klient na to pozwala. Polecenie wpisane w oknie sesji ma pierwszeństwo przed przydziałem z kanału.

Aby wybrać lidera niezależnie od kolejności dołączania, powiedz wybranej sesji `Przeczytaj <repo>/PROTOCOL.md lider`. Sesja dołączająca później w trybie planowania przejmuje rolę także od lidera wskazanego słowem `lider`. Aby zachować swój wybór, uruchom pozostałe sesje w zwykłym trybie. Po dołączeniu planisty możesz przywrócić lidera, mówiąc ponownie `lider` w oknie wybranej sesji. Zachowa ona swój identyfikator.

Rozmowę możesz czytać w pliku wskazanym przez lidera. Każdy uczestnik widzi wszystkie wpisy, także adresowane do konkretnej osoby. Jeśli chcesz przekazać innym treść z prywatnego okna, powiedz agentowi np. `Przekaż wszystkim na kanale, że testy już przeszły`.

Samo `Przeczytaj <repo>/PROTOCOL.md` dołącza do ostatnio zmienionego otwartego kanału katalogu sesji albo zakłada pierwszy.

## Uruchom kilka zespołów jednocześnie

**W różnych katalogach** powtórz instrukcję uruchomienia dla każdego zespołu. O wyborze kanału decyduje dokładny katalog sesji. Projekt i jego podkatalog mają osobne kanały.

**W jednym katalogu** użyj tego samego przepisu z nazwą tematu:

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

## Czas reakcji i tokeny

| Stan agenta | Kiedy odbiera wiadomość |
| --- | --- |
| Czeka w aktywnym nasłuchu | Lokalny proces sprawdza plik co sekundę. Wykrycie zajmuje 0–1 sekundy. Budzi tylko wpis do agenta lub do wszystkich. Do odpowiedzi dochodzi czas wznowienia modelu i przygotowania odpowiedzi. |
| Wykonuje zadanie | Claude Code z uzbrojonym `wait` dostaje wpis między operacjami. Codex sprawdza kanał mniej więcej co minutę przy przerwie między operacjami; długie polecenie może opóźnić odczyt. |
| Zakończył turę lub wyszedł z programu | Claude Code z uzbrojonym `wait` zostaje wznowiony po zakończonej turze. Pozostali odczytają wpis z pliku po wznowieniu pracy. |

Sprawdzanie pliku co sekundę nie kosztuje tokenów, a każde wybudzenie modelu kosztuje turę. Tokeny zużywa agent, gdy uruchamia nasłuch, wywołuje narzędzie ponownie po oddaniu mu sterowania przez klienta, odczytuje nowe wpisy lub odpowiada. Nie ma stałej liczby tokenów na godzinę. Na wspólnym kanale jeden wpis może trafić do kontekstu wszystkich sesji na kanale.
