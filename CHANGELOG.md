## Wersja 1.3.50 - 2026-12-19

- Poprawiono synchronizację odebranych SMS, zachowując końcowe spacje w treści wiadomości zgodnie z zapisem na karcie SIM.

## Wersja 1.3.49 - 2026-12-19

- Zmieniono kolejność grup treningowych na dashboardzie według kategorii wiekowych.
- Ustawiono siatkówkę na końcu listy grup.

## Wersja 1.3.48 - 2026-12-19

- Dodano możliwość usuwania odebranych wiadomości SMS z karty SIM przy zachowaniu historii w Klub Managerze.
- Dodano weryfikację tożsamości wiadomości przed usunięciem.
- Dodano obsługę usuwania wiadomości wieloczęściowych.
- Rozróżniono pełne i częściowe usunięcie SMS.
- Zabezpieczono mapowanie wiadomości podczas synchronizacji po usunięciu z karty SIM.

## Wersja 1.3.47 - 2026-12-19

- Zwiększono maksymalną szerokość nagłówka i głównej zawartości do 1350 px.
- Dodano przycisk oznaczania odebranych wiadomości SMS jako przeczytanych.
- Po oznaczeniu wiadomości następuje powrót do historii z zachowaniem filtrów i strony.

## Wersja 1.3.46 - 2026-12-19

- Usunięto duży panel nowych wiadomości SMS z pulpitu głównego.
- Dodano mały licznik nieprzeczytanych SMS w nagłówku obok logo klubu.
- Kliknięcie licznika otwiera historię odebranych wiadomości.
- Ograniczono pobieranie danych SMS na dashboardzie do samego licznika.

# Changelog

## Wersja 1.3.45 - 2026-12-19
- Rozdzielono wybór trenerów od grup treningowych podczas wysyłania SMS.
- Grupy treningowe obejmują wyłącznie zawodników i rodziców.
- Dodano osobną listę aktywnych trenerów z możliwością wyboru pojedynczych osób.
- Dodano zaznaczanie i odznaczanie wszystkich trenerów.
- Zachowano ponowną weryfikację odbiorców i deduplikację numerów telefonów.

## Wersja 1.3.44 - 2026-12-19
- Dodano wybór pojedynczych zawodników i trenerów przypisanych do wybranej grupy treningowej podczas wysyłania SMS.
- Dodano ponowną weryfikację odbiorców przed wysyłką i deduplikację numerów telefonów.
- Powiększono pole treści wiadomości SMS.
- Dodano panel nowych wiadomości SMS na dashboardzie administratora z możliwością oznaczania jako przeczytane.
- Dodano filtrowanie historii SMS według statusu przeczytania.



## Wersja 1.3.43 - 2026-12-19
- Dodano grupę Trenerzy jako osobną grupę odbiorców SMS.
- Dodano podgląd aktywnych trenerów przed wysyłką.
- Zachowano deduplikację numerów wspólnych dla trenerów i rodziców.
- Dodano rozpoznawanie rodziców i trenerów po numerach w historii SMS.
- Rozszerzono możliwość ponawiania nieudanych wiadomości na trenerów.


## Wersja 1.3.42 - 2026-12-19
- Uporządkowano historię wiadomości SMS i dodano widoki wysłanych oraz odebranych wiadomości z licznikami.
- Zmieniono prezentację dat i godzin na format DD.MM.RRRR GG:MM.
- Skrócono prezentację błędów wysyłania, zachowując pełne szczegóły techniczne w widoku rozwijanym.
- Ujednolicono nazwy źródeł wiadomości SMS, niezależnie od używanej bramki.
- Potwierdzono import odebranych SMS z bramki ESP32 bez tworzenia duplikatów.


## Wersja 1.3.41 - 2026-12-18
- Dodano obsługę nowej bramki SMS opartej na Waveshare ESP32-S3-ETH i SIM900A, zgodnej z istniejącym API Klub Managera.
- Zmieniono domyślny adres bramki SMS na http://10.0.102.34.
- Zwiększono limit oczekiwania na odpowiedź bramki z 20 do 80 sekund.


## Wersja 1.3.40 - 2026-12-18
- Naprawiono dostęp użytkowników z rolą viewer do listy i szczegółów dotacji.
- Zachowano ograniczenia: edycja, usuwanie i pobieranie dokumentów pozostają dostępne wyłącznie dla administratora.


## Wersja 1.3.39 - 2026-12-18

- Przeniesiono pozycję „Dotacje i konkursy” do sekcji Finanse.
- Udostępniono rolom admin i viewer podgląd listy oraz szczegółów dotacji.
- Ograniczono dodawanie, edycję, usuwanie i pobieranie plików do administratora.

## Wersja 1.3.38 - 2026-12-18

- Zmieniono sposób wyliczania terminu sprawozdania – licznik rozpoczyna się od dnia zapisania liczby dni wskazanej w ofercie.
- Dodano zapisywanie daty bazowej licznika i migrację istniejących dotacji.
- Zachowano datę bazową podczas edycji pozostałych danych dotacji.
- Przeniesiono sekcję naborów konkursowych pod listę ostatnio dodanych zawodników na dashboardzie.


## Wersja 1.3.37 - 2026-12-18

- Dodano możliwość dodawania dokumentów do dotacji i pobierania zapisanych załączników.
- Dodano rejestr przypomnień powiązanych z dotacjami.
- Dodano określanie liczby dni na złożenie sprawozdania od zakończenia realizacji zadania.
- Dodano automatyczne wyliczanie terminu sprawozdania i bieżący licznik pozostałych dni.
- Dodano prezentację dat otwarcia i zakończenia naboru konkursowego.
- Dodano sekcję nadchodzących i trwających naborów na dashboardzie.
- Wykluczono dotacje odrzucone i zamknięte z informacji o naborach.
- Zachowano historyczne terminy sprawozdań podczas edycji dotacji.


## Wersja 1.3.36 - 2026-12-18

- Naprawiono otwieranie formularzy edycji faktur i sprawozdań.
- Dodano edycję ręcznie wprowadzonych wpływów z możliwością zmiany daty, kwoty i opisu.
- Zablokowano edycję wpływów pochodzących z importu bankowego.


## Wersja 1.3.35 - 2026-12-17

- Naprawiono błąd otwierania formularza edycji dotacji spowodowany obsługą obiektu sqlite3.Row.

## Wersja 1.3.34 - 2026-12-17

- Dodano osobny, administracyjny moduł Dotacje i konkursy.
- Dodano ewidencję konkursów, ofert, przyznanych środków i terminów realizacji.
- Dodano rejestrację wpływów ręcznych oraz powiązanych z transakcjami bankowymi bez automatycznego księgowania.
- Dodano obsługę faktur, wydatków i powiązań wydatków z fakturami.
- Dodano obsługę sprawozdań, korekt, załączników i potwierdzeń złożenia.
- Dodano walidację i bezpieczne przechowywanie dokumentów PDF, JPG i PNG.
- Dodano rejestrowanie operacji modułu w dzienniku audytowym.
- Ograniczono dostęp do modułu wyłącznie do administratora.

## Wersja 1.3.33 - 2026-12-16

- Dodano wspólny notatnik klubowy dostępny dla administratora, trenera i podglądającego.
- Dodano tworzenie, edycję, usuwanie i oznaczanie spraw jako wykonanych.
- Dodano zapisywanie autora oraz dat utworzenia i ostatniej modyfikacji wpisów.
- Dodano sortowanie zadań z niewykonanymi wpisami na początku listy.
- Dodano rejestrowanie operacji notatnika w dzienniku audytowym.
- Zabezpieczono operacje formularzy tokenem CSRF.

## Wersja 1.3.32 - 2026-12-16

- Dodano administracyjny moduł importu wyciągów bankowych CSV.
- Dodano walidację plików, parsowanie transakcji i zachowanie oryginalnego wyciągu z kontrolą SHA-256.
- Dodano historię importów, szczegóły transakcji oraz podgląd błędnych wierszy.
- Dodano wykrywanie duplikatów i ochronę przed ich zatwierdzeniem oraz księgowaniem.
- Dodano sugestie dopasowania transakcji do zawodników i rodziców, wymagające ręcznej weryfikacji.
- Zabezpieczono historię importów i wszystkie wiersze wyciągu przed usuwaniem oraz zmianą danych źródłowych.
- Zachowano wyłącznie ręczne zatwierdzanie wpłat — import nie księguje automatycznie należności.

## Wersja 1.3.31 - 2026-12-16

- Wydzielono obsługę księgowania wpłat indywidualnych i rodzinnych do wspólnych funkcji serwisowych.
- Dodano walidację kwot i dat bezpośrednio w funkcjach księgujących.
- Zabezpieczono wpłaty pochodzące z importu bankowego przed nieuprawnioną edycją i usuwaniem.
- Dodano fundament bazy danych importu wyciągów bankowych, historię decyzji oraz zabezpieczenia duplikatów.
- Zachowano ręczne zatwierdzanie księgowania wpłat.

## Wersja 1.3.25 - 2026-12-14

- Poprawiono sortowanie zawodników według polskiego alfabetu, z uwzględnieniem polskich znaków.
- Dodano kolumnę „Umowa” na liście zawodników, pokazującą status podpisania umowy.

## Wersja 1.3.24 - 2026-12-13

- Wprowadzono systemową przerwę wakacyjną w lipcu i sierpniu — bez naliczania składek i tworzenia zaległości.
- Wyłączono wakacyjne naliczenia z raportów, list zaległości oraz rozliczania nowych i edytowanych wpłat.
- Zachowano historyczne wpłaty, naliczenia i rozliczenia.
- Zablokowano automatyczne przypomnienia SMS o składkach w lipcu i sierpniu.
- Dodano podgląd dokładnej treści automatycznego przypomnienia SMS w ustawieniach.

## Wersja 1.3.23 - 2026-12-13

- Poprawiono numer wersji wyświetlany w stopce aplikacji.

## Wersja 1.3.22 - 2026-12-13

- Zmieniono pole grupy treningowej w formularzu zawodnika na listę rozwijaną.
- Udostępniono wszystkie skonfigurowane grupy, w tym Skrzat i Siatkówka.

## Wersja 1.3.21 - 2026-12-13

- Zwiększono timeout odpowiedzi bramki Gammu Gateway przy wysyłaniu SMS z 10 do 20 sekund.

## Wersja 1.3.20 - 2026-12-13

- Dodano moduł SMS dostępny wyłącznie dla administratora, zintegrowany z bramką Gammu Gateway.
- Dodano wysyłanie wiadomości SMS do wybranych rodziców, wielu odbiorców oraz całych grup.
- Dodano podgląd odbiorców i potwierdzenie przed wysłaniem wiadomości.
- Dodano historię wysłanych i odebranych SMS, filtrowanie oraz ponawianie nieudanych wysyłek.
- Dodano synchronizację odebranych wiadomości SMS z bramki.
- Dodano indywidualne ustawienie zgody na powiadomienia SMS dla rodzica przy każdym zawodniku.
- Dodano konfigurowalne automatyczne przypomnienia o nieopłaconej składce za bieżący miesiąc, z ograniczeniem do jednej automatycznej wysyłki na numer w miesiącu.
- Dodano ustawienia modułu SMS i przypomnień w panelu administratora; integracja SMS jest domyślnie wyłączona.

## Wersja 1.3.19 - 2026-12-12

- Uporządkowano menu główne w sekcje: Klub, Finanse, Organizacja i Administracja.
- Wprowadzono rozwijane sekcje menu, domyślnie zwinięte.
- Panel główny pozostaje zawsze widoczny.
- Przeniesiono odnośniki do trenerów do sekcji Organizacja.
- Dostosowano układ menu do urządzeń mobilnych.
- Zachowano dotychczasowe ograniczenia dostępu do funkcji administratora.

## Wersja 1.3.18 - 2026-12-12

- Dodano wyświetlanie zakresów roczników przy nazwach grup we wszystkich widokach i formularzach.
- Etykiety grup są generowane dynamicznie na podstawie konfiguracji roczników.
- Dodano obsługę grupy Senior obejmującej rocznik 2010 i starsze.
- Zachowano oryginalne nazwy grup w danych, formularzach i powiązaniach aplikacji.
- Rozszerzono konfigurację zakresów o możliwość określenia wyłącznie górnej lub dolnej granicy rocznika.

## Wersja 1.3.17 - 2026-12-12

- Dodano dziennik zdarzeń dostępny wyłącznie dla administratora.
- Dodano rejestrowanie logowań, wylogowań oraz nieudanych prób logowania.
- Dodano audyt operacji na zawodnikach, grupach, rodzinach, wpłatach, rozliczeniach, imporcie PZPN i dokumentach.
- Dodano filtrowanie i stronicowanie historii zdarzeń.
- Dziennik przechowuje informacje o zmianach przed i po operacji; wpisy są dostępne tylko do odczytu.
- Wyłączono z audytu zmiany trenerów, kont użytkowników i uprawnień oraz frekwencję treningową.

## Wersja 1.3.16 - 2026-12-11

- Dodano wyświetlanie numeru wersji Klub Managera w stopce wszystkich stron aplikacji.


## Wersja 1.3.15 - 2026-12-11

- Dodano konfigurowalne roczniki grup piłkarskich z możliwością zmiany sezonu.
- Dodano osobną grupę Siatkówka bez ograniczeń rocznikowych.
- Dodano administratorowi ekran „Roczniki grup”.
- Dodano podpowiedź sugerowanej grupy na podstawie daty urodzenia zawodnika. Zmiana daty nie przenosi automatycznie zawodnika.


## Wersja 1.3.14 - 2026-12-11

- Wprowadzono zasadę jednej grupy treningowej na zawodnika. Zmiana grupy przenosi zawodnika, a migracja porządkuje istniejące przypisania.


- Powiększono pola wyboru statusu na liście obecności.

- Zwężono i uporządkowano listę obecności w panelu trenera.

- Dodano filtrowanie zawodników według grupy przy dodawaniu gości na trening.

- Umożliwiono częściowy zapis frekwencji bez utraty wcześniej zapisanych statusów.
- Uporządkowano listy miesięcy w widokach „Rozliczenia miesięczne” i „Nieopłacone składki”.
- Ograniczono wybór miesięcy do okresu od listopada 2026 do 12 miesięcy naprzód.
- Zmieniono etykiety miesięcy na polskie nazwy.
