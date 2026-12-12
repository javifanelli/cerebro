# ☁️ Conseguir la maquina gratis de Oracle

Oracle regala una maquina bastante potente (**VM.Standard.A1.Flex**: 4 nucleos ARM y 24 GB
de memoria), que le vendria muy bien al cerebro de Trumi. El problema: en muchas regiones
casi nunca tiene lugar libre, y al crearla dice **"Out of host capacity"**.

`conseguir_maquina.py` la pide una y otra vez (cada minuto y medio, mas o menos) hasta que
sale, y entonces **avisa por Telegram** con la IP publica. Esta pensado para dejarlo
corriendo en la Raspberry, que esta prendida todo el tiempo.

Solo pide tamaños **"Always Free"** (como mucho 4 OCPU y 24 GB) y con el disco de fabrica,
asi que no deberia costar nada. Igual, conviene que la cuenta de Oracle **no** este pasada a
"Pay As You Go".

---

## 1. Una llave para que la Raspberry pueda hablar con Oracle

1. En la pagina de Oracle: arriba a la derecha, el muñequito → **My profile** (o "User
   settings") → **API keys** (puede estar dentro de "Tokens and keys") → **Add API key**.
2. Elegi **Generate API key pair** y toca **Download private key**. Se baja un archivo `.pem`.
3. Toca **Add**. Oracle muestra un texto de configuracion ("Configuration file preview"):
   copialo.
4. En la Raspberry:

   ```bash
   mkdir -p ~/.oci && nano ~/.oci/config     # pegar el texto que mostro Oracle
   ```

   y cambia la ultima linea por `key_file=~/.oci/oracle.pem`.
5. Pasa el `.pem` de la compu a la Raspberry (por ejemplo con `scp`) y dejalo como
   `~/.oci/oracle.pem`. Despues: `chmod 600 ~/.oci/oracle.pem ~/.oci/config`

Esa llave es como la contraseña de la cuenta de Oracle: **no se sube a ningun repo**.

## 2. Un bot de Telegram para los avisos

Conviene un bot nuevo, separado del de Pitri:

1. En Telegram, hablale a **@BotFather** → `/newbot` → elegi un nombre. Te da el **token**.
2. Mandale cualquier mensaje a tu bot nuevo (si no, no te puede escribir).
3. Para saber tu **chat id**, hablale a **@userinfobot**: te contesta con tu "Id".

## 3. Instalar y configurar (en la Raspberry)

```bash
cd ~/cerebro && git pull
cd oracle
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp config.ejemplo.json config.json
nano config.json
```

En `config.json`:

| Ajuste | Que poner |
|---|---|
| `nombre` | El nombre de la maquina en Oracle (`cerebro`) |
| `llave_publica` | La llave **publica** para entrar por SSH: la linea `ssh-ed25519 AAAA...` que muestra `Get-Content $HOME\.ssh\oracle.pub` en la compu |
| `tamanos` | Que tamaños probar. Pide uno por vez, rotando: el primero, despues el segundo, y vuelve a empezar |
| `espera_s` | Cuantos segundos esperar entre un pedido y el siguiente (como minimo 60, o Oracle se enoja y contesta 429) |
| `telegram_token`, `telegram_chat_id` | Los del paso 2 |
| `compartimento`, `subred` | Dejalos vacios: usa el principal y la primera subred publica que encuentre |

`config.json` no se sube al repo.

Hace falta tener una **red con subred publica** en Oracle. Si ya intentaste crear la maquina
desde la pagina, seguro quedo creada. Si no: ☰ → **Networking → Virtual cloud networks** →
**Start VCN Wizard** → **Create VCN with Internet Connectivity**.

## 4. Probar y dejarlo andando

```bash
venv/bin/python conseguir_maquina.py --probar
```

Revisa la llave, la red y la imagen, y te manda un Telegram de prueba, **sin pedir la
maquina**. Si llego el mensaje, dejalo corriendo como servicio:

```bash
sed "s/USUARIO/$USER/g" buscar-maquina.service | sudo tee /etc/systemd/system/buscar-maquina.service
sudo systemctl daemon-reload
sudo systemctl enable --now buscar-maquina
journalctl -u buscar-maquina -f        # para ver como va
```

- Avisa cuando **empieza**, una vez **por dia** (para saber que sigue vivo) y cuando
  **consigue la maquina**.
- **Si le escribis al bot** (cualquier cosa, por ejemplo `/estado`), te contesta como va:
  cuantos intentos lleva, cuando fue el ultimo y que dijo Oracle. Solo le contesta a tu chat
  (el de `config.json`); a cualquier otro lo ignora.
- Cuando la consigue, termina solo y no vuelve a pedir otra.
- Si ya hay una maquina con ese nombre, no pide otra.
- Si la configuracion esta mal (la llave de Oracle, por ejemplo), avisa por Telegram y se frena.

Cuando ya tengas la maquina: `sudo systemctl disable --now buscar-maquina`.
