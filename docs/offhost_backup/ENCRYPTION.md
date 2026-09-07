# P0.7D · шифрование и ключи

## Механизм

Backup использует OpenSSL CMS EnvelopedData с AES-256-GCM. Это зрелая реализация authenticated encryption. Ciphertext создаётся на Server A до off-host transfer. При любом изменении GCM authentication tag проверка расшифрования завершается отказом.

Receipt содержит SHA-256 ciphertext, размер, SHA-256 внутреннего manifest и SHA-256 fingerprint X.509 recipient certificate. При restore проверяется, что выбран именно сертификат из receipt. Receipt не содержит private key или passphrase.

## Расположение ключей

* Server A: `~/.config/agropipe/offhost-backup-public.pem`, только публичный сертификат, режим `0600`;
* Mac: `~/.config/agropipe/offhost-backup-private.pem`, private key для автоматической hourly verification, режим `0600`, каталог `0700`;
* Mac: `~/.config/agropipe/offhost-backup-public.pem`, соответствующий публичный сертификат;
* независимый recovery path: password-protected PKCS#8 export private key в iCloud Drive. Passphrase задаёт оператор локально и не передаёт в чат, repository, shell history или docs.

Private key не копируется на Server A, не входит в Git и не входит в backup archive. Автоматическая копия на Mac и ciphertext хранятся на одном устройстве, поэтому полный компромисс Mac остаётся риском конфиденциальности. От потери Server A это не зависит. Зашифрованная recovery copy в iCloud защищает от физической потери Mac, но требует сохранности отдельной passphrase и доступа к iCloud account.

## Создание production key pair

Выполняется один раз на Mac:

```bash
umask 077
mkdir -p ~/.config/agropipe
openssl req -x509 -newkey rsa:3072 \
  -keyout ~/.config/agropipe/offhost-backup-private.pem \
  -out ~/.config/agropipe/offhost-backup-public.pem \
  -days 3650 -nodes -subj '/CN=Agropipe Off-host Backup/'
chmod 600 ~/.config/agropipe/offhost-backup-private.pem \
  ~/.config/agropipe/offhost-backup-public.pem
```

Публичный сертификат копируется на Server A. Private key туда не передаётся.

## Independent recovery copy

В интерактивном Terminal на Mac, чтобы passphrase не попадала в автоматизацию:

```bash
mkdir -p "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Agropipe Recovery"
openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 600000 \
  -in ~/.config/agropipe/offhost-backup-private.pem \
  -out "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Agropipe Recovery/offhost-backup-private-encrypted.pem"
chmod 600 "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Agropipe Recovery/offhost-backup-private-encrypted.pem"
```

После создания export проверяется интерактивно:

```bash
openssl pkey \
  -in "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Agropipe Recovery/offhost-backup-private-encrypted.pem" \
  -pubout -out /tmp/agropipe-recovered-public.pem
openssl x509 -in ~/.config/agropipe/offhost-backup-public.pem -pubkey -noout \
  | openssl pkey -pubin -outform DER | openssl sha256
openssl pkey -in /tmp/agropipe-recovered-public.pem -pubin -outform DER \
  | openssl sha256
rm /tmp/agropipe-recovered-public.pem
```

Два SHA-256 должны совпасть. Утрата одновременно рабочего private key, encrypted recovery export или его passphrase делает существующие backup objects необратимо нерасшифровываемыми.

## Rotation

Новый key pair создаётся рядом со старым. Сначала выполняются production backup и restore drill новым ключом. Старый private key удалять нельзя, пока retention содержит объекты, зашифрованные на старый сертификат. Для каждого поколения ключа хранится отдельная encrypted recovery copy с fingerprint и датой без включения secret material в документацию.
