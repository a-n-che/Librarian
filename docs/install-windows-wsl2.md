# Установка на Windows с WSL 2 и Docker Desktop

Релиз `librarian-1.2.1-src.tar.gz` собирается в Linux-контейнеры. На Windows их запускает Docker Desktop с движком WSL 2. Команды `docker compose` и установщик выполняются из терминала Ubuntu, веб-интерфейс открывается обычным браузером Windows. Отдельная установка Docker Engine внутри Ubuntu при таком способе создаёт конфликт двух движков. [Docker Desktop с WSL 2](https://docs.docker.com/desktop/features/wsl/)

## 1. Подготовка Windows

Понадобятся поддерживаемая 64-битная Windows на процессоре Intel/AMD с аппаратной виртуализацией, включённой в BIOS/UEFI, актуальная WSL версии не ниже 2.1.5, доступ в интернет и место на диске для виртуальных дисков WSL и Docker Desktop. При сборке 1.0 в тестовой ВМ было занято до **75 ГиБ** вместе с Ubuntu, кэшем BuildKit и дополнительным профилем. Docker показывал по 32,6 ГБ для приложения и индексатора, которые разделяли 13 слоёв, и 4,87 ГБ для конвертера. В 1.2 режим без Qwen исключает около 15,2 ГБ загружаемых весов. Выделите запас для текущих и предыдущих образов, оригиналов, результатов обработки и поисковых индексов. Память рассчитывайте на одновременную работу приложения, индексатора, OpenSearch, PostgreSQL и конвертера; в локальном режиме BGE загружается в двух процессах. Windows также нужна память сверх выделенной WSL. Для служебной установки учитывайте условия Docker Desktop: в частности, для государственных организаций Docker указывает платную подписку. [Требования Windows и условия Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/)

Откройте **PowerShell от имени администратора** и проверьте `wsl --list --verbose`. Для новой установки выполните:

~~~powershell
wsl --install -d Ubuntu
~~~

Если Windows запросит перезагрузку, перезагрузите компьютер. Откройте **Ubuntu** из меню «Пуск» и при первом старте создайте пользователя Linux и его пароль. Для уже установленной Ubuntu используйте её имя из первой команды. В PowerShell выполните:

~~~powershell
wsl --update
wsl --version
wsl --list --verbose
~~~

В строке Ubuntu нужно число `2` в столбце `VERSION`. Если там `1`, сохраните работу в Ubuntu и выполните `wsl --set-version Ubuntu 2` (подставьте точное имя дистрибутива). [Установка WSL, документация Microsoft](https://learn.microsoft.com/en-us/windows/wsl/install)

Установите **Docker Desktop for Windows x86_64** из официального дистрибутива и запустите его. В **Settings → General** включите **Use the WSL 2 based engine**, если переключатель доступен. В **Resources → WSL Integration** включите интеграцию с вашей Ubuntu и примените изменения. Если вкладки с дистрибутивами нет, переключитесь на **Linux containers**. [Установка Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) · [Интеграция WSL](https://docs.docker.com/desktop/features/wsl/)

## 2. Проверка движка, ядра и места

В **терминале Ubuntu** запустите:

~~~bash
uname -m
LC_ALL=C /lib64/ld-linux-x86-64.so.2 --help | grep 'x86-64-v2'
free -h
df -h "$HOME"
docker version
docker buildx version
docker compose version
docker run --rm hello-world
python3 --version
~~~

Ожидаются `x86_64`, `x86-64-v2` с пометкой `supported`, секции `Client` и `Server` у Docker и сообщение `Hello from Docker!`. При отсутствии Python установите его **в Ubuntu** через `sudo apt-get update && sudo apt-get install -y python3 tar curl`. Если памяти мало, проверьте лимиты WSL в настройках Windows/WSL, а свободное место — также на диске, где Docker Desktop хранит свой виртуальный диск. [Настройки ресурсов WSL](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)

Для OpenSearch проверьте параметр ядра именно у движка Docker. В **PowerShell**, при запущенном Docker Desktop:

~~~powershell
wsl -d docker-desktop -u root -- sysctl vm.max_map_count
~~~

Минимум — `262144`. Только если текущее значение меньше, выполните `wsl -d docker-desktop -u root -- sysctl -w vm.max_map_count=262144` и проверьте повторно. После перезапуска WSL или Docker Desktop проверьте значение снова. Для постоянного задания можно добавить `sysctl.vm.max_map_count=262144` к существующему `kernelCommandLine` в секции `[wsl2]` файла `%UserProfile%\.wslconfig`. Для применения сохраните данные всех дистрибутивов, закройте Docker Desktop, выполните `wsl --shutdown`, снова запустите Desktop и проверьте фактическое значение. [OpenSearch 2.17 на Docker Desktop](https://docs.opensearch.org/2.17/install-and-configure/install-opensearch/docker/) · [Настройки .wslconfig](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)

## 3. Распаковка и выбор моделей

Загрузите архив на Windows. Затем в **терминале Ubuntu** скопируйте его в домашний каталог Linux. В примере замените `ИМЯ_WINDOWS` именем своего профиля или подставьте свой фактический путь. Исходники проекта и каталог документов в файловой системе Ubuntu дают Linux-права и более предсказуемую производительность bind-mount. Рабочая папка доступна из Проводника Windows через `\\wsl.localhost\Ubuntu\home`. [Рекомендации Docker по файлам в WSL](https://docs.docker.com/desktop/features/wsl/best-practices/)

~~~bash
cd "$HOME"
cp "/mnt/c/Users/ИМЯ_WINDOWS/Downloads/librarian-1.2.1-src.tar.gz" .
tar -xzf librarian-1.2.1-src.tar.gz
cd "$HOME/librarian-1.2.1"
mkdir -p "$HOME/librarian-documents/Проверка"
test -e "$HOME/librarian-documents/Проверка/start.md" || printf '%s\n' '# Склад' 'Инвентаризация проходит в пятницу.' > "$HOME/librarian-documents/Проверка/start.md"
realpath "$HOME/librarian-documents"
python3 deploy/install.py
~~~

В первом вопросе вставьте абсолютный путь, который вывел `realpath` (например `/home/ivan/librarian-documents`). Документы должны читаться UID/GID `10001:10001` в контейнерах. При импорте через Проводник можно положить документ в подпапку «Проверка» и запустить пересканирование.

1. Введите путь к каталогу оригиналов. На следующем экране Enter отключает языковую модель. Выбор `2` подключает внешний OpenAI-совместимый API, `3` включает встроенную Qwen2.5-7B-Instruct.
2. Для эмбеддингов Enter выбирает локальную BGE-M3. Выбор `2` подключает отдельный внешний API. Для API укажите базовый URL с нужным префиксом (например `http://192.168.1.60:8080/v1`), идентификатор модели и, если требуется, ключ. Для внешней LLM пустой идентификатор включает выбор через `/models`. Для эмбеддингов введите точный идентификатор модели сервера. Адрес должен открываться **из контейнеров** приложения и индексатора. Ключ вводится скрыто.
3. Проверьте сводку. Действие `1` сохраняет `.env`, собирает образы, запускает семь сервисов и выполняет `deploy/check_stack.py`. Действие `2` только записывает конфигурацию. После редактирования `.env` запустите `python3 deploy/install.py` и явно выберите `1`. Тот же порядок подходит для повтора после прерванной сборки: ранее созданные пароли сохранятся.

При настройках по умолчанию загружается около 2,3 ГБ весов BGE. Выбор встроенной Qwen добавляет около 15,2 ГБ её весов. Модели Docling, системные пакеты, библиотеки и слои образов занимают дополнительное место при всех вариантах. Для первого запуска нужны Docker Hub, Debian, PyPI, npm, Hugging Face и доступ к адресам, на которые эти службы перенаправляют загрузки.

Если внешний сервер моделей работает на самой Windows, в URL из контейнера обычно используют `host.docker.internal`; например, `http://host.docker.internal:11434/v1`. Проверьте, принимает ли ваш сервер запросы с сети Docker Desktop. Для модели на другой машине укажите LAN IP или DNS этой машины. [Сетевые адреса Docker Desktop](https://docs.docker.com/desktop/features/networking/)

## 4. Первый вход с Windows или из LAN

**Только на своём компьютере.** Если требуется доступ только из браузера Windows, на финальном шаге установщика сначала выберите `2`. Откройте `.env` в Ubuntu (`nano .env`), установите `LIBRARIAN_HTTP_BIND=127.0.0.1`, сохраните файл и запустите установщик ещё раз с вариантом `1`. В браузере Windows откройте `http://localhost:8000/setup`. Токен прочитайте в своём терминале Ubuntu:

~~~bash
cd "$HOME/librarian-1.2.1"
grep '^LIBRARIAN_SETUP_TOKEN=' .env
~~~

Введите значение после `=` и задайте имя и пароль первого администратора. Для следующих входов открывайте `http://localhost:8000/`. Создайте базу знаний из подпапки «Проверка», дождитесь индексации и найдите фразу «Инвентаризация проходит в пятницу».

**Доступ с другого компьютера.** Стандартная привязка проекта — `0.0.0.0`. Если раньше был указан `127.0.0.1`, замените его в `.env` на `0.0.0.0` и в Ubuntu выполните `docker compose up -d --wait librarian-app`. Docker Desktop публикует порт на стороне Windows. Для браузера другого ПК нужен `http://ЛОКАЛЬНЫЙ_IP_WINDOWS:8000/`. Используйте адрес физического Wi-Fi/Ethernet адаптера Windows. Порт приложения регулируется `LIBRARIAN_HTTP_PORT` в `.env`. [Публикация портов Docker Desktop](https://docs.docker.com/desktop/features/networking/)

Найдите адрес командой `ipconfig` в PowerShell. На самом ПК проверьте `Test-NetConnection 127.0.0.1 -Port 8000`. На рабочей станции выполните `Test-NetConnection 192.168.1.50 -Port 8000`, подставив LAN IP Windows-хоста. Если порт блокирует брандмауэр Windows, пример **для администратора PowerShell** разрешает его из выбранной частной сети. Замените подсеть, порт и профиль на свои, согласованные с локальными правилами:

~~~powershell
Get-NetConnectionProfile
New-NetFirewallRule -DisplayName "Библиотекарь HTTP из LAN" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8000 -RemoteAddress 192.168.1.0/24 -Profile Private
~~~

На доменном профиле обычно применяется централизованное правило. Публикацию в этой схеме выполняет Docker Desktop; переадресация `netsh interface portproxy` для собственного IP виртуальной Ubuntu не требуется. При доступе по сети с недоверенными узлами используйте HTTPS-прокси. [Фильтрация трафика Docker Desktop](https://docs.docker.com/desktop/features/networking/) · [Правила брандмауэра Microsoft](https://learn.microsoft.com/en-us/powershell/module/netsecurity/new-netfirewallrule)

## 5. Сохранение данных и обновление

Для обновления действующей версии 1.2.0 до 1.2.1 в том же каталоге используйте отдельный скрипт. Запустите его в терминале Ubuntu рядом с рабочим `compose.yml`. [Установка патча и откат](update-patch.md)

Перед обновлением сохраните `.env` с правами `600`, свои Compose override-файлы, каталог оригиналов и согласованную копию томов `pgdata`, `results`, `qdrant-data`, `os-data`, `valkey-data`. Начиная с версии 1.2 сохраняйте также `model-data` с моделями, загруженными через кабинет. В `.env` находятся пароли и ключ шифрования. Для холодной копии в окно обслуживания остановите стек командой `docker compose stop`, сделайте резервную копию хранилищ и затем запустите `docker compose start`. Копия одной PostgreSQL не содержит оригиналы, опубликованные архивы и внешние индексы. Проверьте восстановление на отдельном стенде.

Для обновления распакуйте новый архив рядом с прежним каталогом. В новый каталог перенесите действующий `.env`, настройки привязки порта и свои override-файлы. Сохраните имя проекта Compose (по умолчанию `librarian`), имена томов и путь к оригиналам. Сверьте `docker compose ls` и `docker compose config --volumes` до запуска. Запустите `python3 deploy/install.py` и выберите `1`: установщик использует существующие параметры, после старта приложение применит миграции. Базы `pgdata` ранних сборок, в `.env` которых отсутствуют `PG_MIGRATOR_PASSWORD` и `PG_RUNTIME_PASSWORD`, требуют отдельного шага создания ролей; последовательность приведена в [разделе обновления README](../README.md). Сохраните тома при остановке и замене контейнеров: ключ `-v` у `docker compose down` удаляет тома проекта.

Пример для перехода с `1.1.0` на `1.2.1` после резервного копирования. В строке `old` укажите каталог своей действующей установки. Архив должен лежать в `$HOME`. Выполняйте этот блок в Ubuntu.

~~~bash
old="$HOME/librarian-1.1.0"
cd "$HOME"
tar -xzf librarian-1.2.1-src.tar.gz
cd librarian-1.2.1
if [ ! -e .env ] && [ ! -L .env ]; then
  cp -p "$old/.env" .env && chmod 600 .env
fi
for f in compose.override.yml compose.override.yaml; do
  if [ -f "$old/$f" ] && [ ! -e "$f" ]; then cp -p "$old/$f" "./$f"; fi
done
docker compose config --quiet
docker compose config --volumes
~~~

Если в 1.1 для эмбеддингов был выбран источник **Из сети**, перед пересозданием прежнего контейнера выполните перенос его точной ревизии. [Перенос прежней сетевой модели](../README.md#если-в-11-использовался-источник-эмбеддингов-из-сети)

Проверьте, что `.env` скопирован именно из рабочего проекта. При нестандартном `COMPOSE_FILE` перенесите и перечисленные в нём файлы; локальные правки внутри старого базового Compose-файла перенесите в override или поддерживаемые настройки нового релиза. Для установленной 1.1, если её инсталлятор записал выбор моделей и этими параметрами должен управлять веб-интерфейс, **перед первым запуском 1.2** выполните в новом каталоге `python3 deploy/init_env.py --migrate-model-settings`. Скрипт перенесёт прежние переменные моделей в однократные начальные значения и сохранит исходную конфигурацию в `.env.before-model-settings`. Храните эту копию с правами `600`, она содержит секреты. Явно закреплённые оператором переменные можно оставить. На обычном переходе с `1.1.0` завершите обновление командой `python3 deploy/install.py`, выбрав `1`.

Если при переходе **со старой метабазы** конфигурация требует отсутствующие пароли `PG_MIGRATOR_PASSWORD` или `PG_RUNTIME_PASSWORD`, выполните после резервного копирования:

~~~bash
python3 deploy/init_env.py --upgrade-existing
docker compose stop librarian-app librarian-index librarian-convert
docker compose up -d --no-deps --wait postgres
docker compose exec -T postgres sh /docker-entrypoint-initdb.d/10-roles.sh
python3 deploy/install.py
~~~

В последнем меню выберите `1`. Для текущей базы с уже созданными обеими ролями достаточно обычной команды обновления.

Каталог оригиналов из этой инструкции находится в Ubuntu. Именованные тома Docker Desktop находятся в его хранилище. Один `wsl --export Ubuntu ...` сохраняет дистрибутив Ubuntu, но не отдельный диск данных Docker Desktop. Для полной копии остановленного Docker Desktop используйте порядок, соответствующий вашей версии Desktop, или сохраните именованные тома отдельно после остановки приложения. [Резервное копирование Docker Desktop](https://docs.docker.com/desktop/settings-and-maintenance/backup-and-restore/)

## 6. Диагностика

В Ubuntu из каталога проекта:

~~~bash
docker compose config --quiet
docker compose ps -a
docker compose logs --tail=80 librarian-app librarian-convert librarian-index
docker compose logs --tail=60 postgres valkey qdrant opensearch
df -h
docker system df
~~~

При `unhealthy` смотрите журнал конкретного сервиса. При `OOMKilled` проверьте доступную память и лимиты контейнеров. Если база пуста, проверьте, что подпапка содержит файлы и что приложение и конвертер видят её с правами UID/GID `10001:10001`. Команда ниже показывает файлы под той же учётной записью, что и рабочий процесс.

~~~bash
docker compose exec -T librarian-convert sh -c 'id; ls -ld /entry /entry/Проверка; ls -l /entry/Проверка'
~~~

Если `docker version` показывает только клиент, запустите Docker Desktop и проверьте WSL Integration для используемой Ubuntu. Если Windows открывает сайт через localhost, а другие ПК не подключаются, проверьте `docker compose port librarian-app 8000` в Ubuntu и профиль/правило брандмауэра Windows. Для OpenSearch проверьте `vm.max_map_count` в `docker-desktop`. При нехватке диска проверьте свободное место внутри Ubuntu и на томе Windows, где хранится виртуальный диск Desktop.
