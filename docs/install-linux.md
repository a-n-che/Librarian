# Установка на Linux — Debian или Ubuntu

Результатом будет сервер «Библиотекарь» 1.2.1 на машине Linux x86-64. Веб-интерфейс и API по умолчанию слушают TCP 8000. Подойдёт, например, Debian 12/13 или Ubuntu Server 24.04 LTS с systemd. Команды ниже выполняет администратор в Bash (`sudo -i`). Архив `librarian-1.2.1-src.tar.gz` предварительно скопируйте в `/opt`.

## Проверка машины

~~~bash
cat /etc/os-release
dpkg --print-architecture
LC_ALL=C /lib64/ld-linux-x86-64.so.2 --help | grep 'x86-64-v2'
nproc
free -h
df -h /opt /var/lib
ip -br -4 address
~~~

Ожидается `amd64`; строка `x86-64-v2` должна содержать `supported`. Эта архитектура нужна образу OpenSearch 2.17.1. В виртуальной машине имеет значение CPU, который видит гость. При сборке 1.0 в тестовой ВМ было занято до **75 ГиБ** вместе с Ubuntu, кэшем BuildKit и дополнительным профилем. Docker показывал по 32,6 ГБ для приложения и индексатора, которые разделяли 13 слоёв, и 4,87 ГБ для конвертера. В 1.2 режим без Qwen исключает около 15,2 ГБ загружаемых весов. Выделите запас для текущих и предыдущих образов, оригиналов, результатов обработки и поисковых индексов. Память рассчитывайте на одновременную работу приложения, индексатора, OpenSearch, PostgreSQL и конвертера; в локальном режиме BGE загружается в двух процессах.

OpenSearch требует `vm.max_map_count` не ниже `262144`. Проверьте текущее значение. Если оно меньше, блок поднимет его сейчас и сохранит в отдельном файле для последующих загрузок. Более высокое значение сохранится. [OpenSearch 2.17, настройка Linux для Docker](https://docs.opensearch.org/2.17/install-and-configure/install-opensearch/docker/)

~~~bash
sysctl vm.max_map_count
if [ "$(sysctl -n vm.max_map_count)" -lt 262144 ]; then
  printf '%s\n' 'vm.max_map_count=262144' > /etc/sysctl.d/90-librarian-opensearch.conf
  sysctl -p /etc/sysctl.d/90-librarian-opensearch.conf
fi
~~~

## Установка Docker Engine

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

## Каталог документов и сборка

Для новой установки выполните команды ниже. В `/srv/documents/Проверка` появится один пробный документ с фразой для поиска. Можно использовать свой существующий каталог. Приложение и конвертер читают оригиналы от имени `10001:10001`; им нужны чтение файлов и чтение/проход по каталогам выбранного источника.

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

## Вход и проверка поиска

Узнайте IPv4-адрес нужного сетевого интерфейса командой `ip -br -4 address`. На рабочем компьютере откройте `http://IP_СЕРВЕРА:8000/setup`. В консоли самого сервера получите токен:

~~~bash
cd /opt/librarian-1.2.1
grep '^LIBRARIAN_SETUP_TOKEN=' .env
~~~

Введите значение после знака равенства в форму и создайте первого администратора. Последующие входы выполняются на `http://IP_СЕРВЕРА:8000/`. В разделе «Базы знаний» создайте базу для подпапки «Проверка». Дождитесь индексации и найдите фразу «Инвентаризация проходит в пятницу». Состояния конвертации и поисковых каналов видны в карточке базы и в «Мониторинге».

При стандартной конфигурации порт опубликован на `0.0.0.0`. Чтобы привязать сервис к определённому IPv4 или только к localhost, выберите действие `2` до первой сборки, задайте в `.env` `LIBRARIAN_HTTP_BIND=192.168.1.50` или `LIBRARIAN_HTTP_BIND=127.0.0.1` и замените пример адресом хоста. Номер порта задаёт `LIBRARIAN_HTTP_PORT`. Для доверенной LAN используйте адрес сервера. Для удалённого доступа через недоверенную сеть используйте HTTPS-прокси; настройки заголовков приведены в [README](../README.md). Учитывайте обработку Docker опубликованных портов при настройке фильтрации: обычные правила UFW для входа на сам хост могут не охватывать перенаправленный трафик Docker. [Документация Docker о фильтрации опубликованных портов](https://docs.docker.com/engine/network/packet-filtering-firewalls/)

## Данные и обновление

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

## Диагностика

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

Если с сервера `curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/` не возвращает `200`, уточните выбранную привязку адреса командой `docker compose port librarian-app 8000`; затем проверьте опубликованный адрес обычным GET. Если GET работает локально, а рабочая станция не подключается, проверьте маршрут, межсетевые экраны и выбранную подсеть. При ошибке доступа к внешней модели проверьте `/v1`, её идентификатор, авторизацию и сетевую доступность из контейнеров.
