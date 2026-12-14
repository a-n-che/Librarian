# Проброс SMB-шары в непривилегированный LXC (Proxmox) с Docker внутри

Пошаговая инструкция для случая: SMB-шара на внешнем сервере, LXC-контейнер в Proxmox (unprivileged), внутри LXC — Docker, и внутрь Docker-контейнера нужна папка с SMB-шары.

## Почему просто `mount -t cifs` внутри LXC не работает

Непривилегированный LXC не имеет прав на привилегированные операции, включая `mount`. Поэтому шару нужно монтировать **на хосте Proxmox**, а внутрь LXC пробрасывать через bind-mount.

Дополнительная сложность: в непривилегированном LXC все UID/GID сдвинуты на `+100000` относительно хоста. Поэтому файлы, смонтированные на хосте от `root` (UID 0), внутри LXC выглядят как `nobody` (65534). Это нужно учитывать при настройке прав.

---

## Шаг 1. Подготовка на хосте Proxmox

Установить пакет для CIFS (если ещё не установлен):

```bash
apt update && apt install -y cifs-utils
```

Создать файл с учётными данными (чтобы пароль не светился в `ps` и истории команд):

```bash
cat > /etc/backup-files/<SHARE_NAME>.credentials <<'EOF'
username=<USERNAME>
password=<PASSWORD>
domain=<DOMAIN>
EOF

chmod 600 /etc/backup-files/<SHARE_NAME>.credentials
```

Создать точку монтирования:

```bash
mkdir -p /mnt/lxc_shares/<MOUNT_POINT_NAME>
```

---

## Шаг 2. Монтирование шары на хосте Proxmox

> ⚠️ Если эта же шара (или её корень) уже смонтирована для другого LXC — **не перемонтируйте** её. Создайте **второе независимое** монтирование той же шары в отдельную точку с другими опциями. Это безопасно: ядро держит для каждой точки отдельный CIFS-сеанс, существующие монтирования не затрагиваются.

Пример для read-only доступа «для всех»:

```bash
mount -t cifs "//<SHARE_HOST>/<SHARE_NAME>/<PATH_INSIDE_SHARE>" \
  /mnt/lxc_shares/<MOUNT_POINT_NAME> \
  -o credentials=/etc/backup-files/<SHARE_NAME>.credentials,\
vers=2.1,sec=ntlmsspi,\
iocharset=utf8,_netdev,\
uid=100000,gid=100000,forceuid,forcegid,\
dir_mode=0555,file_mode=0444,noperm,ro
```

Ключевые параметры:

| Параметр | Зачем |
|---|---|
| `uid=100000,gid=100000,forceuid,forcegid` | Владелец файлов — `root` внутри LXC (0 + 100000) |
| `dir_mode=0555,file_mode=0444` | Все директории `r-xr-xr-x`, файлы `r--r--r--` — читать и входить может любой UID |
| `noperm` | Заставить клиент использовать `dir_mode`/`file_mode`, игнорируя права с сервера |
| `ro` | Страховка на уровне ядра |
| `vers=2.1,sec=ntlmsspi` | Должно соответствовать тому, что поддерживает сервер (при ошибке пробуйте `vers=3.0`, `3.1.1`) |
| `iocharset=utf8` | Корректные кириллические имена |

Проверить, что смонтировалось и содержимое видно:

```bash
findmnt /mnt/lxc_shares/<MOUNT_POINT_NAME>
ls -la /mnt/lxc_shares/<MOUNT_POINT_NAME> | head
ls -ldn /mnt/lxc_shares/<MOUNT_POINT_NAME>
```

Ожидаемо: `dr-xr-xr-x ... 100000 100000` и список файлов.

---

## Шаг 3. Постоянное монтирование (fstab)

Добавить в `/etc/fstab` строку (для автоподъёма после перезагрузки):

```
//<SHARE_HOST>/<SHARE_NAME>/<PATH_INSIDE_SHARE> /mnt/lxc_shares/<MOUNT_POINT_NAME> cifs credentials=/etc/backup-files/<SHARE_NAME>.credentials,ro,vers=2.1,sec=ntlmsspi,uid=100000,gid=100000,forceuid,forcegid,file_mode=0444,dir_mode=0555,noperm,iocharset=utf8,nosuid,nodev,noexec,_netdev,nofail 0 0
```

Применить:

```bash
systemctl daemon-reload
mount -a
findmnt /mnt/lxc_shares/<MOUNT_POINT_NAME>
```

`nofail` — чтобы хост грузился, даже если шара недоступна.

---

## Шаг 4. Проброс в LXC через `lxc.mount.entry`

Остановить контейнер:

```bash
pct stop <CONTAINER_ID>
```

Открыть конфиг:

```bash
nano /etc/pve/lxc/<CONTAINER_ID>.conf
```

Убедиться, что нет старых `mp[n]:` или `lxc.mount.entry:`, указывающих на тот же путь. Добавить **одну** строку:

```
lxc.mount.entry: /mnt/lxc_shares/<MOUNT_POINT_NAME> srv/<TARGET_DIR>/<SUBDIR> none bind,create=dir 0 0
```

Разбор:

- Источник — ASCII-путь без пробелов, чтобы не возиться с экранированием.
- Цель — **без ведущего слэша** (`srv/...` — это `/srv/...` внутри LXC). Пробелы в целевом пути заменяются на `\040`.
- `create=dir` — LXC сам создаст целевую директорию, если её нет.
- `ro` **не указывать** — в некоторых версиях `pve-container` read-only точки на bind-mount валят контейнер (`failed to propagate uid and gid to mountpoint: Read-only file system`). Read-only уже обеспечен на уровне CIFS-монтирования (`ro` в `mount`).

Запустить контейнер:

```bash
pct start <CONTAINER_ID>
```

Проверить изнутри:

```bash
pct enter <CONTAINER_ID>
findmnt /srv/<TARGET_DIR>/<SUBDIR>
ls -la /srv/<TARGET_DIR>
ls -la /srv/<TARGET_DIR>/<SUBDIR> | head
ls -ldn /srv/<TARGET_DIR>/<SUBDIR>
exit
```

Ожидаемо: `findmnt` показывает источник `/mnt/lxc_shares/<MOUNT_POINT_NAME>`, `ls` — содержимое шары, режим `dr-xr-xr-x`.

---

## Шаг 5. Использование в Docker-контейнере

Внутри Docker-контейнера пробросить папку как volume с флагами `rshared` (видимость события монтирования из LXC) и `ro` (защита от записи):

**`docker-compose.yml`:**

```yaml
services:
  <SERVICE>:
    volumes:
      - /srv/<TARGET_DIR>/<SUBDIR>:/<PATH_IN_CONTAINER>:rshared,ro
```

**`docker run`:**

```bash
docker run ... -v /srv/<TARGET_DIR>/<SUBDIR>:/<PATH_IN_CONTAINER>:rshared,ro ...
```

Проверить из Docker:

```bash
docker exec <DOCKER_CONTAINER> id
docker exec <DOCKER_CONTAINER> ls -ln /<PATH_IN_CONTAINER> | head
docker exec <DOCKER_CONTAINER> cat "/<PATH_IN_CONTAINER>/<FILE>"
```

Если процесс в Docker работает от непривилегированного UID (например, `1000`), а на шаре режим `0555`/`0444` — чтение и вход будут доступны, потому что `r-x` дан «остальным». Запись невозможна ни при каких условиях — это и есть цель read-only схемы.

---

## Диагностика проблем

### Контейнер не стартует после добавления `lxc.mount.entry`

```bash
journalctl -u pve-container@<CONTAINER_ID> --no-pager -n 50
```

Наиболее частые причины:

- Цель указана с ведущим слэшем (`/srv/...` вместо `srv/...`).
- Пробелы в путях не заменены на `\040`.
- Кириллица в конфиге «побилась» при сохранении — используйте ASCII-путь на хосте (отдельное монтирование в `/mnt/lxc_shares/...`).
- Указан `ro` в bind-монтировании — уберите.

### Смонтировалось, но внутри LXC/Docker пусто

Проверить по цепочке:

```bash
# 1. Монтирование на хосте
findmnt /mnt/lxc_shares/<MOUNT_POINT_NAME>
ls -la /mnt/lxc_shares/<MOUNT_POINT_NAME> | head

# 2. Монтирование внутри LXC
pct enter <CONTAINER_ID>
findmnt /srv/<TARGET_DIR>/<SUBDIR>
ls -la /srv/<TARGET_DIR>/<SUBDIR> | head

# 3. Что видит Docker
docker inspect --format '{{range .Mounts}}{{.Type}} {{.Source}} -> {{.Destination}} (propagation={{.Propagation}}, ro={{not .RW}}){{"\n"}}{{end}}' <DOCKER_CONTAINER>
docker exec <DOCKER_CONTAINER> ls -la /<PATH_IN_CONTAINER>
```

Если в п.3 `Source` указывает не на `/srv/<TARGET_DIR>/<SUBDIR>` — поправьте `docker-compose.yml` / `docker run`. Если `propagation` пустой или `private` — добавьте `:rshared` к volume.

### `Permission denied` при входе в папку

Проверить режим на хосте:

```bash
ls -ldn /mnt/lxc_shares/<MOUNT_POINT_NAME>
```

- `dr-xr-xr-x` (555) — доступ есть у всех, проблема не в правах (смотрите AppArmor, см. ниже).
- `dr-x------` (500) — `noperm` не сработал. Проверьте, что он есть в `findmnt`, и что сервер SMB не принудительно выставляет свои режимы. Если `noperm` не помогает — используйте **idmapped mount** внутри LXC (см. ниже).

### Проверка доступа к шаре напрямую, минуя mount.cifs

`smbclient` работает независимо от опций `mount.cifs` — это «золотой стандарт» диагностики:

```bash
smbclient "//<SHARE_HOST>/<SHARE_NAME>" -A /etc/backup-files/<SHARE_NAME>.credentials -c 'ls'
smbclient "//<SHARE_HOST>/<SHARE_NAME>" -A /etc/backup-files/<SHARE_NAME>.credentials -c 'cd "<PATH_INSIDE_SHARE>"; ls'
```

- Если `smbclient` показывает файлы, а `mount.cifs` — нет → проблема в опциях монтирования.
- Если `smbclient` тоже пуст или `NT_STATUS_ACCESS_DENIED` → у пользователя нет прав на эту папку. Используйте другую учётную запись.

### `noperm` не сработал — idmapped mount (точечный обход)

Если режимы так и остались `0500`, а менять CIFS-опции нельзя — «пересчитать» UID для отдельной точки внутри LXC:

```bash
pct enter <CONTAINER_ID>

mkdir -p /srv/<SHIFTED_DIR>
mount --bind /srv/<TARGET_DIR>/<SUBDIR> /srv/<SHIFTED_DIR>
mount -o remount,X-mount.idmap=u:<DOCKER_UID>:0:1,g:<DOCKER_GID>:0:1 /srv/<SHIFTED_DIR>

ls -ln /srv/<SHIFTED_DIR>
```

Где `<DOCKER_UID>` — UID процесса в Docker (например, `1000`). В Docker монтировать уже `/srv/<SHIFTED_DIR>`. Требуется Proxmox 8.x, ядро 6.5+, `util-linux` 2.38+.

> Настройка не переживает перезапуск LXC — вынести в systemd-юнит или `/etc/rc.local` внутри контейнера.

### AppArmor блокирует доступ

Проявляется как `Permission denied` при корректных правах. Проверить:

```bash
dmesg | grep -i apparmor | tail
```

Обходные пути:

- Для одного Docker-контейнера: `docker run --security-opt apparmor=unconfined ...` (или `security_opt: [apparmor=unconfined]` в compose).
- Для всего LXC: добавить в `/etc/pve/lxc/<CONTAINER_ID>.conf` строку `lxc.apparmor.profile: unconfined` и перезапустить контейнер. Менее безопасно, но иногда необходимо для Docker в LXC.

---

## Что НЕ делать

- **Не монтируйте SMB-шару напрямую внутри непривилегированного LXC** через `mount -t cifs` — получите `Operation not permitted`.
- **Не перемонтируйте существующую рабочую шару** с другими опциями «на месте» — создайте отдельное независимое монтирование в другую точку.
- **Не указывайте `ro` в `lxc.mount.entry`** — известный баг в `pve-container`, из-за которого контейнер не стартует.
- **Не используйте `mp[n]` для вложенных путей** (`/srv/documents/Стандарты` внутри уже смонтированного `/srv/documents`) — Proxmox не создаёт вложенные структуры. Для этого только `lxc.mount.entry` с `create=dir`.
- **Не указывайте цель `lxc.mount.entry` с ведущим слэшем** — синтаксис требует `srv/path`, а не `/srv/path`.
- **Не забывайте про `:rshared`** в Docker volume, если папка пробрасывается из LXC через bind-mount — иначе Docker-контейнер увидит пустую папку.