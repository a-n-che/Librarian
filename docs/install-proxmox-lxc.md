# Установка на Proxmox VE в контейнере LXC

Эта инструкция разворачивает «Библиотекарь» 1.2.1 **в отдельном непривилегированном LXC** с Debian 12/13 или Ubuntu Server 24.04 LTS. Docker и семь сервисов приложения будут работать внутри гостя. Веб-интерфейс доступен с рабочего компьютера по IP контейнера. Команды для хоста Proxmox и для гостя сгруппированы отдельно.

## 1. Подготовка на хосте Proxmox VE

1. В веб-интерфейсе PVE откройте хранилище с шаблонами, раздел **CT Templates**, загрузите шаблон Debian или Ubuntu с архитектурой amd64. В **Create CT** выберите свободный CT ID, задайте пароль или SSH-ключ администратора и оставьте **Unprivileged container** включённым.
2. Проверьте свободное место на хранилище PVE, выделите ресурсы CT и диск под Docker. При сборке 1.0 в тестовой ВМ было занято до **75 ГиБ** вместе с Ubuntu, кэшем BuildKit и дополнительным профилем. Docker показывал по 32,6 ГБ для приложения и индексатора, которые разделяли 13 слоёв, и 4,87 ГБ для конвертера. В 1.2 режим без Qwen исключает около 15,2 ГБ загружаемых весов. Выделите запас для текущих и предыдущих образов, оригиналов, результатов обработки и поисковых индексов. Память рассчитывайте на одновременную работу приложения, индексатора, OpenSearch, PostgreSQL и конвертера; в локальном режиме BGE загружается в двух процессах. Проверьте совместимость файловой системы гостя с драйвером Docker по выводу `docker info`.
3. Подключите сетевой интерфейс к мосту вашей LAN (часто `vmbr0`), задайте адрес, шлюз и работающий DNS либо используйте DHCP с закреплённым адресом. В **CT → Options → Features** включите **Nesting** и **keyctl**. Сохраните остальные флаги существующего контейнера. Для применения изменённых features нужен полный цикл остановки/запуска гостя в согласованное окно. На новом CT выставьте их до первого запуска. Требования `keyctl` и `nesting` описаны в [руководстве Proxmox по настройкам LXC](https://github.com/proxmox/pve-docs/blob/master/generated/pct.conf.5-opts.adoc).

В **Shell узла PVE**, от root, замените пример `123` реальным номером CT:

~~~bash
CTID=123
pct status "$CTID"
pct config "$CTID" | grep -E '^(unprivileged|features|cores|memory|rootfs|net0):'
~~~

Ожидаются `unprivileged: 1`, оба флага в `features` и нужный bridge. Если CT новый, остановлен и строка `features` отсутствует, их можно установить одной командой `pct set "$CTID" --features nesting=1,keyctl=1`. Если строка уже есть, переключите флаги через интерфейс, чтобы сохранить её остальное содержимое.

Настройка ядра выполняется **на узле PVE**, поскольку контейнеры LXC используют ядро хоста. Значение относится ко всему узлу.

OpenSearch требует `vm.max_map_count` не ниже `262144`. Проверьте текущее значение. Если оно меньше, блок поднимет его сейчас и сохранит в отдельном файле для последующих загрузок. Более высокое значение сохранится. [OpenSearch 2.17, настройка Linux для Docker](https://docs.opensearch.org/2.17/install-and-configure/install-opensearch/docker/)

~~~bash
sysctl vm.max_map_count
if [ "$(sysctl -n vm.max_map_count)" -lt 262144 ]; then
  printf '%s\n' 'vm.max_map_count=262144' > /etc/sysctl.d/90-librarian-opensearch.conf
  sysctl -p /etc/sysctl.d/90-librarian-opensearch.conf
fi
~~~

Запустите выключенный CT через интерфейс или `pct start "$CTID"`. Скопируйте архив `librarian-1.2.1-src.tar.gz` в `/opt` **внутри LXC** привычным способом. Если архив уже загружен в `/root` на узле PVE, доступны команды:

~~~bash
pct push "$CTID" /root/librarian-1.2.1-src.tar.gz /opt/librarian-1.2.1-src.tar.gz
pct enter "$CTID"
~~~

## 2. Проверка гостя и установка Docker

**Все дальнейшие Bash-команды выполняйте в консоли LXC от root.**

~~~bash
cat /etc/os-release
dpkg --print-architecture
LC_ALL=C /lib64/ld-linux-x86-64.so.2 --help | grep 'x86-64-v2'
sysctl vm.max_map_count
ip -br -4 address
ip route
free -h
df -h /opt /var/lib
getent hosts download.docker.com
~~~

Ожидаются `amd64`, `x86-64-v2` с пометкой `supported`, `vm.max_map_count` не менее 262144 и адрес LAN на интерфейсе гостя. Если `/opt` пока отсутствует, создайте его командой `mkdir -p /opt`.

При уже установленном Docker выполните проверки в конце раздела. Следующие команды предназначены для чистой Debian или Ubuntu. Если узел обслуживает другие контейнеры или Kubernetes, сначала проверьте установленные пакеты и зависимости. В официальных руководствах Docker перечислены конфликтующие системные пакеты, в том числе `docker.io`, `podman-docker` и отдельно установленный `containerd`. [Docker Engine для Debian](https://docs.docker.com/engine/install/debian/) · [Docker Engine для Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

~~~bash
apt-get update
apt-get install -y ca-certificates curl python3 tar
. /etc/os-release
case "$ID" in
  debian|ubuntu) ;;
  *) echo "Эта команда рассчитана на Debian или Ubuntu"; exit 1 ;;
esac
arch=$(dpkg --print-architecture)
[ "$arch" = amd64 ] || { echo "Сборка требует amd64"; exit 1; }
suite=${UBUNTU_CODENAME:-$VERSION_CODENAME}
install -d -m 0755 /etc/apt/keyrings
curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/$ID
Suites: $suite
Components: stable
Architectures: $arch
Signed-By: /etc/apt/keyrings/docker.asc
EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker
~~~

Проверьте движок, сборщик и Compose. У `docker version` должны появиться обе секции, `Client` и `Server`. Тестовый контейнер должен напечатать `Hello from Docker!` и завершиться.

~~~bash
docker version
docker buildx version
docker compose version
docker run --rm hello-world
~~~

Если `hello-world` завершается ошибкой `permission denied` или `operation not permitted`, сначала проверьте features CT и версию пакетов PVE/LXC на хосте. Сверьте журнал ядра PVE и журнал `docker.service` гостя. Ошибки overlay проверяют по `docker info`, типу хранилища и сообщению демона. Приложению достаточно непривилегированного гостя с работающим Docker. Возможности и особенности вложенной изоляции описаны в [руководстве Proxmox по контейнерам](https://github.com/proxmox/pve-docs/blob/master/pct.adoc).

## 3. Первичная сборка

Каталог `/srv/documents` в примере принадлежит файловой системе LXC. Сервис смонтирует его как `/entry` для чтения. Если оригиналы приходят с отдельной файловой системы, сначала смонтируйте её в госте и проверьте права UID/GID `10001:10001` **внутри CT**. При bind-mount с узла PVE его UID зависит от настроек idmap; не переносите число UID на хост без проверки соответствия.

~~~bash
cd /opt
tar -xzf librarian-1.2.1-src.tar.gz
cd /opt/librarian-1.2.1
mkdir -p /srv/documents/Проверка
test -e /srv/documents/Проверка/start.md || printf '%s\n' '# Склад' 'Инвентаризация проходит в пятницу.' > /srv/documents/Проверка/start.md
python3 deploy/install.py
~~~

1. Введите путь к каталогу оригиналов. На следующем экране Enter отключает языковую модель. Выбор `2` подключает внешний OpenAI-совместимый API, `3` включает встроенную Qwen2.5-7B-Instruct.
2. Для эмбеддингов Enter выбирает локальную BGE-M3. Выбор `2` подключает отдельный внешний API. Для API укажите базовый URL с нужным префиксом (например `http://192.168.1.60:8080/v1`), идентификатор модели и, если требуется, ключ. Для внешней LLM пустой идентификатор включает выбор через `/models`. Для эмбеддингов введите точный идентификатор модели сервера. Адрес должен открываться **из контейнеров** приложения и индексатора. Ключ вводится скрыто.
3. Проверьте сводку. Действие `1` сохраняет `.env`, собирает образы, запускает семь сервисов и выполняет `deploy/check_stack.py`. Действие `2` только записывает конфигурацию. После редактирования `.env` запустите `python3 deploy/install.py` и явно выберите `1`. Тот же порядок подходит для повтора после прерванной сборки: ранее созданные пароли сохранятся.

При настройках по умолчанию загружается около 2,3 ГБ весов BGE. Выбор встроенной Qwen добавляет около 15,2 ГБ её весов. Модели Docling, системные пакеты, библиотеки и слои образов занимают дополнительное место при всех вариантах. Для первого запуска нужны Docker Hub, Debian, PyPI, npm, Hugging Face и доступ к адресам, на которые эти службы перенаправляют загрузки.

## 4. Первый вход с рабочего места

В госте выполните:

~~~bash
ip -br -4 address
docker compose port librarian-app 8000
grep '^LIBRARIAN_SETUP_TOKEN=' .env
~~~

На компьютере в LAN откройте `http://IP_КОНТЕЙНЕРА:8000/setup`, введите значение после `LIBRARIAN_SETUP_TOKEN=` и задайте имя и пароль первого администратора. Для следующих входов открывайте `http://IP_КОНТЕЙНЕРА:8000/`. В кабинете «Базы знаний» выберите подпапку «Проверка», дождитесь индексации и найдите в поиске фразу «Инвентаризация проходит в пятницу».

По умолчанию TCP 8000 публикуется на всех IPv4-интерфейсах LXC. Если нужно слушать только адрес LAN гостя или сменить порт, выберите действие `2` инсталлятора и до сборки добавьте в `.env` `LIBRARIAN_HTTP_BIND=<IPv4 гостя>`, а в существующей строке `LIBRARIAN_HTTP_PORT` укажите желаемый порт. При включённом межсетевом экране Proxmox разрешите вход на этот TCP-порт **к CT** из вашей подсети. Доступ к хранилищам и внутреннему health-порту для рабочего места не требуется.

## 5. Резервная копия и обновление

Для обновления действующей версии 1.2.0 до 1.2.1 в том же каталоге используйте отдельный скрипт. Запустите его рядом с рабочим `compose.yml`. [Установка патча и откат](update-patch.md)

Перед обновлением сохраните `.env` с правами `600`, свои Compose override-файлы, каталог оригиналов и согласованную копию томов `pgdata`, `results`, `qdrant-data`, `os-data`, `valkey-data`. Начиная с версии 1.2 сохраняйте также `model-data` с моделями, загруженными через кабинет. В `.env` находятся пароли и ключ шифрования. Для холодной копии в окно обслуживания остановите стек командой `docker compose stop`, сделайте резервную копию хранилищ и затем запустите `docker compose start`. Копия одной PostgreSQL не содержит оригиналы, опубликованные архивы и внешние индексы. Проверьте восстановление на отдельном стенде.

Для обновления распакуйте новый архив рядом с прежним каталогом. В новый каталог перенесите действующий `.env`, настройки привязки порта и свои override-файлы. Сохраните имя проекта Compose (по умолчанию `librarian`), имена томов и путь к оригиналам. Сверьте `docker compose ls` и `docker compose config --volumes` до запуска. Запустите `python3 deploy/install.py` и выберите `1`: установщик использует существующие параметры, после старта приложение применит миграции. Базы `pgdata` ранних сборок, в `.env` которых отсутствуют `PG_MIGRATOR_PASSWORD` и `PG_RUNTIME_PASSWORD`, требуют отдельного шага создания ролей; последовательность приведена в [разделе обновления README](../README.md). Сохраните тома при остановке и замене контейнеров: ключ `-v` у `docker compose down` удаляет тома проекта.

Пример для перехода с `1.1.0` на `1.2.1` после резервного копирования. В строке `old` укажите каталог своей действующей установки. Архив должен лежать в `/opt`.

~~~bash
old="/opt/librarian-1.1.0"
cd "/opt"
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

При резервном копировании LXC с помощью `vzdump` проверьте, какие управляемые тома входят в задание резервного копирования. Содержимое bind-mount каталогов, включая оригиналы с PVE или сетевого хранилища, сохраняйте отдельно. [Proxmox о точках монтирования и резервном копировании](https://github.com/proxmox/pve-docs/blob/master/pct.adoc)

## 6. Если сервис не отвечает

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

Для разделения сетевой ошибки и ошибки приложения выполните в LXC `curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/`. При явной привязке в `LIBRARIAN_HTTP_BIND` подставьте этот адрес. Если GET возвращает `200` внутри гостя, проверьте IP назначения с рабочего места, правила CT/PVE и маршрутизацию LAN. Если не стартует OpenSearch, сверьте значение `vm.max_map_count` **на хосте и в CT** и проверьте память гостя.
