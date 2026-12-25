#!/usr/bin/env python3
"""Silence sentry: alerts when a client wrote and nobody answered.

Why it exists
-------------
On 2026-08-02 a client sent the data she had been asked for, got silence back,
and went to bed believing she had failed. The fix was already applied and nobody
told her. The cause was not the bridge, which was alive: it was that the only
watch over the channel ran INSIDE an agent session, and a session is not
infrastructure.

This script answers for nobody. It only breaks the silence: if a client message
goes past the threshold with no reply, it alerts through whichever channel
applies (see "ONE FILE, TWO HOMES"). The operator decides what to do.

TWO SENSORS, ONE SENTRY (Aug 6). It was born watching only WhatsApp and email
had NO durable watch at all: the only way to find out was for someone to ask. On
Aug 5 that cost two client emails unread for two days, because the only watcher
of the mailbox lived inside a session and died with it. Email belongs here, not
in a separate script, because the operator question was never "did they answer
on WhatsApp?" but "did the client answer?": the unit is the CLIENT, not the
channel.

The `wa-` name fell short with that change. Renaming it touches two live systemd
units and several importers, so it goes as its own separate change.

ONE FILE, TWO HOMES (Aug 11). The support bridge moved to an AWS instance and
the sentry stayed on the laptop measuring a database that was no longer there,
so it shut down and nobody watched any channel. The answer was NOT to copy the
script to the server: two copies drift apart on the first tweak and then the two
mechanisms contradict each other, which is worse than one. What changes between
the two homes is the ENVIRONMENT, not the logic:

    WA_VIGIA_CONFIG   config path                (def. ~/.claude/company/...)
    WA_VIGIA_ESTADO   anti-repeat state path     (def. ~/.cache/...)
    WA_VIGIA_CANAL    gmail | canario | whatsapp (def. gmail)
    WA_VIGIA_GMAIL    archivos | secretsmanager  (def. archivos)
    WA_VIGIA_WA_DEST  destination number of the whatsapp channel (or config)
    WA_VIGIA_WA_ENDPOINT  bridge REST (def. http://127.0.0.1:8081/api/send)

`gmail` does not send the mail from here: it exits with an error and systemd
fires `OnFailure=wa-alerta@%N.service`, which is what holds the OAuth. `canario`
publishes the alert ITSELF to the same SNS topic the Cloudflare canary is
subscribed to. `whatsapp` sends the alert through the support bridge (local REST
127.0.0.1:8081) to the operator number; that number comes from the private
config or from the environment, NEVER from this file, which is public.

THE CREDENTIAL SOURCE IS ENVIRONMENT TOO (Aug 11). The mail sensor looked for
the Gmail credential as FILES in `~/.gmail-mcp/`, so on the instance it skipped
itself and no sender stayed watched: the laptop had the timer off and the server
could not look at the mailbox. That is a blind spot wearing the face of a
healthy sentry. `WA_VIGIA_GMAIL=secretsmanager` reads the SAME credential from
AWS Secrets Manager with the instance role, IN MEMORY: requested, used and
dropped. It never touches the server disk, not even briefly, because an instance
disk can be carried off and a secret on disk is a lost secret. The default stays
`archivos`: the laptop does not change.

Design
------
- Reads the PRIVATE config (`company/config/wa-puentes.json`). The JIDs and the
  domains are client data and this file lives in a public repo, so there are
  none here. The SNS topic ARN lives there too: it carries the account number
  and that number is not published.
- Database in READ-ONLY mode. The sentry never writes to the bridge, and against
  Gmail it only does GET.
- Alerts ONCE per message. If the client sends another one and that one also
  goes unanswered, it does alert again, because it is a new silence.
- Each sensor brings its own noise filter, and both exist for the same reason: a
  sentry that shouts about something that needs no reply trains the operator to
  ignore it, and there the mechanism dies. On WhatsApp it is the
  acknowledgements; on email it is the autoresponders.
- A network failure of the mail sensor does NOT take down the WhatsApp one. It
  is reported as noise and the run continues, because "nothing arrived" and "I
  could not look" must not look the same.
- And that "I could not look" TRAVELS IN THE ALERT, not only in the journal. A
  sentry that checks one sensor out of two and alerts as if it had checked both
  is a false green: the operator reads "one silence" and understands "only one",
  when the truth is "one of the ones I could look at". So every alert carries
  its coverage line, including when coverage is complete.
- `--selftest` exercises both sensors without touching anything real and without
  going to the network. The test times are RELATIVE to `ahora` on purpose: with
  fixed stamps, a sign error passes anyway and the test approves a dead detector.

GREEN HAS TO BE ASSERTED (Aug 11). The sentry only spoke when there was NEW
silence, so from the dashboard side the absence of an alert meant two OPPOSITE
things: "they already answered" or "the sentry died". A dashboard that cannot
tell them apart cannot paint an honest green, and a green nobody asserts is
guesswork. So every publication closes with a structured block carrying the
state of ALL the watched entries, the healthy ones included:

    --- canario:v1 ---
    {"emisor":..,"ts":..,"cobertura":{..},"chats":[{..}]}

Rules of the block, which are a contract with the receiver and are not changed
from one side alone:
- `chats` carries every chat and sender that COULD be measured on that pass. A
  healthy one goes with `silencio_min: null` and `desde: null`; without the
  healthy ones there are no greens. What could NOT be looked at stays OUT of the
  list on purpose: sending it with null would be saying "this is fine" without
  having seen it, the same false green in another disguise. Whoever could not be
  looked at shows up in `cobertura`.
- `cliente` is the identity (a client can have several channels) and `canal` is
  `whatsapp` or `correo`. Both come from the config, they are not guessed here.
- `id` is a stable, unique slug: client name, channel and a signature of the JID
  or the domain. Stable across runs and without publishing the identifier.
- `prueba` marks what comes from a fixture or a test run, so the receiver
  excludes it from the dashboard. Turned on with WA_VIGIA_PRUEBA=1 or by a
  config entry.
- `cobertura` says which sensors managed to look, with their reason.

THE PULSE (Aug 11). The block is useless if the sentry only publishes when
something fails: a dashboard without fresh data cannot paint green, only grey.
So on the `canario` channel the full state is republished every
WA_VIGIA_PULSO_MIN minutes (def. 30) even with not a single silence. Not every
5, which is how often the timer runs, because an alert every 5 minutes turns
into noise and noise gets ignored. On the `gmail` channel there is NO pulse:
there "alerting" means exiting with an error and that would send an email every
half hour.

Usage
-----
    wa-sin-respuesta.py              # check and alert on the chosen channel
    wa-sin-respuesta.py --seco       # compute and print, publishing nothing
    wa-sin-respuesta.py --selftest   # test the logic without touching anything real
"""
import argparse
import hashlib
import io
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Las tres rutas y el canal salen del entorno para que el MISMO archivo corra en
# la laptop y en la instancia. Lo que cambia entre las dos casas es donde estan
# las cosas, no que hace el vigia.
CONFIG = Path(os.environ.get(
    "WA_VIGIA_CONFIG",
    str(Path.home() / ".claude" / "company" / "config" / "wa-puentes.json")))
ESTADO = Path(os.environ.get(
    "WA_VIGIA_ESTADO", str(Path.home() / ".cache" / "wa-sin-respuesta.json")))
CANALES = ("gmail", "canario", "whatsapp")
FUENTES_GMAIL = ("archivos", "secretsmanager")

# Marca del bloque estructurado. Es contrato con el receptor: si cambia aqui y
# no alla, el tablero deja de leer el estado y no lo dice, que es justo el modo
# de fallo silencioso que este bloque vino a matar.
MARCA_BLOQUE = "--- canario:v1 ---"
PULSO_MIN = 30

# Credencial de correo. En ~/.gmail-mcp hay DOS archivos con refresh_token y
# solo uno LEE: token.json trae scope gmail.compose (redacta, da 403 al listar)
# y credentials.json trae gmail.modify. Leer el equivocado cuesta un
# diagnostico falso de "faltan permisos".
GMAIL_CRED = Path.home() / ".gmail-mcp" / "credentials.json"
GMAIL_KEYS = Path.home() / ".gmail-mcp" / "gcp-oauth.keys.json"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"


def parse_ts(s):
    """El puente guarda '2026-08-03 04:32:36.862676867-06:00'.

    fromisoformat no traga 9 digitos de fraccion, asi que se recorta a 6. Es
    truncado, no redondeo: para medir minutos de silencio da exactamente igual.
    """
    s = s.strip()
    if "." in s:
        cabeza, resto = s.split(".", 1)
        digitos = ""
        for ch in resto:
            if ch.isdigit():
                digitos += ch
            else:
                resto = resto[len(digitos):]
                break
        else:
            resto = ""
        s = f"{cabeza}.{digitos[:6]}{resto}"
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.astimezone()


# Acuses de recibo: cierran la conversacion, no piden respuesta. Un vigia que
# grita por un "Enterada" entrena al operador a ignorarlo, y ahi se muere el
# mecanismo. Por eso el filtro es DOBLE y a proposito conservador: la frase
# tiene que estar en esta lista Y el mensaje tiene que ser corto. Asi
# "gracias, pero me sigue fallando" si avisa, porque no es corto.
ACUSES = {
    "ok", "oka", "okay", "okey", "va", "vale", "sale", "listo", "enterada",
    "enterado", "enteradas", "gracias", "graciasss", "perfecto", "excelente",
    "de acuerdo", "muchas gracias", "va que va", "buenas noches", "buen dia",
    "nos vemos", "nos vemos manana", "nos vemos mañana", "si", "sí", "sip",
}
LARGO_ACUSE = 25


def es_acuse(texto, media):
    """True si el ultimo mensaje del cliente cierra en vez de preguntar."""
    if media:                     # una foto o un audio casi siempre pide algo
        return False
    t = (texto or "").strip().lower()
    if not t:
        return False
    if len(t) > LARGO_ACUSE:
        return False
    # se quitan signos y emoji del final para que "Enterada 👍" siga contando
    limpio = "".join(c for c in t if c.isalpha() or c.isspace()).strip()
    return limpio in ACUSES


# El gemelo de FRASES_AUTO (correo) para WhatsApp. Un mensaje de ausencia de
# WhatsApp Business lo escribe una maquina y nadie espera respuesta a el, pero
# NO lo caza `es_acuse`: ese filtro exige menos de 25 caracteres y un away
# message ronda los cien. Se encontro en produccion: el ancla de un grupo quedo
# clavada en un "no podemos responder" de la vispera, asi que la alerta reporto
# 1114 minutos de espera cuando la pregunta viva tenia 13.
#
# La lista es corta y conservadora a proposito. Un falso positivo aqui CALLA a
# un cliente real, que es el error caro; un falso negativo solo avisa de mas.
# Por eso solo entran frases que declaran indisponibilidad, nunca cortesias
# sueltas: "gracias por tu mensaje" puede encabezar una pregunta de verdad.
FRASES_AUTO_WA = (
    "no podemos responder", "no puedo responder en este momento",
    "mensaje automatico", "mensaje automático",
    "respuesta automatica", "respuesta automática",
    "fuera de nuestro horario", "fuera de horario de atencion",
    "fuera de horario de atención", "estamos fuera de la oficina",
)


def es_auto_wa(texto):
    """True si el mensaje es un aviso de ausencia de WhatsApp Business."""
    t = (texto or "").lower()
    return any(f in t for f in FRASES_AUTO_WA)


def no_espera(texto, media):
    """True si ese mensaje no deja a nadie esperando respuesta.

    Une los dos motivos por los que un entrante no arranca reloj: cierra la
    conversacion (`es_acuse`) o lo escribio una maquina (`es_auto_wa`). Va en
    una sola puerta para que el ancla y el ultimo entrante no puedan divergir.
    """
    return es_acuse(texto, media) or es_auto_wa(texto)


def es_prueba():
    """True cuando la corrida NO es operacion real.

    El receptor excluye del tablero todo lo que venga marcado, asi que probar
    en la instancia no ensucia el verde de un cliente. Va por entorno y no por
    una bandera de linea de comandos porque el timer no pasa banderas.
    """
    return os.environ.get("WA_VIGIA_PRUEBA", "").strip().lower() in (
        "1", "true", "si", "sí", "yes")


def _ascii_slug(s):
    """Texto a minusculas sin acentos ni signos. Vacio si no queda nada."""
    t = unicodedata.normalize("NFD", str(s or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    limpio = "".join(c if (c.isascii() and c.isalnum()) else "-" for c in t)
    return "-".join(p for p in limpio.split("-") if p)[:40]


def slug_vigilado(cliente, canal, clave):
    """Slug ESTABLE y unico por chat o remitente.

    Estable porque solo depende de la config, no de la corrida: el receptor
    junta lecturas de distintas vueltas por este id y si cambiara, cada aviso
    inventaria un cliente nuevo. La `clave` (el JID o el dominio) entra HASHEADA
    y no en claro: el id viaja a un tablero y un JID es dato de cliente.
    """
    base = _ascii_slug(cliente) or _ascii_slug(canal) or "vigilado"
    firma = hashlib.sha256(f"{canal}|{clave}".encode()).hexdigest()[:10]
    return f"{base}-{canal}-{firma}"


def estado_vigilado(cliente, canal, clave, etiqueta, minutos=None, desde=None,
                    prueba=False):
    """Una linea del bloque. `minutos`/`desde` en None = sano, sin silencio."""
    return {
        "id": slug_vigilado(cliente, canal, clave),
        "cliente": cliente,
        "canal": canal,
        "etiqueta": etiqueta,
        "silencio_min": minutos,
        "desde": desde,
        "prueba": bool(prueba) or es_prueba(),
    }


def ultimo(con, jid, entrante):
    """Ultimo mensaje del chat. entrante=True -> del cliente; False -> nuestro."""
    fila = con.execute(
        "SELECT id, timestamp, media_type, content FROM messages "
        "WHERE chat_jid = ? AND is_from_me = ? ORDER BY timestamp DESC LIMIT 1",
        (jid, 0 if entrante else 1),
    ).fetchone()
    return fila


# Cuantos entrantes se traen para buscar donde empezo la espera. Un tope hace
# falta porque un chat sin respuesta puede tener miles; si se agota, el silencio
# reportado se queda CORTO, nunca largo, que es el lado seguro del error.
LIMITE_ENTRANTES = 500


def espera_abierta(con, jid, t_sal_otro=None):
    """(primer entrante sin contestar, cuantos hay). (None, 0) si no hay espera.

    `t_sal_otro` is the newest outgoing message of the same person on another
    bridge (a chat that declares `puentes`). A reply there answers this chat
    too: the person was answered, only through a different number.

    EL RELOJ ARRANCA EN EL PRIMERO, NO EN EL ULTIMO (11-ago). Se medía desde el
    ULTIMO entrante, asi que cada mensaje nuevo del cliente REINICIABA el reloj:
    entre mas insistia una persona, menos probable era la alarma. Con umbral de
    20 minutos, alguien que escribe cada 15 no disparaba un aviso NUNCA. Se
    encontro en produccion: 23 minutos de espera reportados como verde, porque
    el ultimo mensaje de la persona llevaba 15.

    La espera empieza cuando la persona se queda sin respuesta, o sea en el
    PRIMER entrante posterior a nuestro ultimo saliente. Los mensajes que manda
    despues no reinician nada; si acaso son senal de que lleva mas rato ahi.

    La comparacion se hace con `parse_ts` y no en SQL: el puente guarda la marca
    como texto con desfase horario, y comparar eso como cadena es una trampa.
    """
    sal = ultimo(con, jid, False)
    t_sal = parse_ts(sal[1]) if sal else None
    if t_sal_otro and (t_sal is None or t_sal_otro > t_sal):
        t_sal = t_sal_otro
    filas = con.execute(
        "SELECT id, timestamp, media_type, content FROM messages "
        "WHERE chat_jid = ? AND is_from_me = 0 ORDER BY timestamp DESC LIMIT ?",
        (jid, LIMITE_ENTRANTES),
    ).fetchall()
    pendientes = []
    for f in filas:                  # vienen de lo mas nuevo a lo mas viejo
        if t_sal and parse_ts(f[1]) <= t_sal:
            break                    # aqui ya contestamos: lo de atras no espera
        pendientes.append(f)
    # Se podan los mas viejos que no dejan a nadie esperando. En esta lista los
    # mas viejos van al FINAL, porque viene ordenada de nuevo a viejo. Sin esta
    # poda el reloj arrancaba en un aviso de ausencia o en un "gracias" que
    # nadie contesto, y la antiguedad reportada era la de ese mensaje muerto en
    # vez de la de la pregunta viva.
    while pendientes and no_espera(pendientes[-1][3], pendientes[-1][2]):
        pendientes.pop()
    if not pendientes:
        return None, 0
    return pendientes[-1], len(pendientes)


def revisa(cfg, ahora=None, estados=None, cobertura=None):
    """Silencios de WhatsApp que superan el umbral.

    `estados` es una lista donde se ANOTA el estado de cada chat que SI se pudo
    medir, sano o no. Sin los sanos el tablero no puede pintar un verde: la
    ausencia de aviso significa a la vez "ya contestaron" y "el vigia se murio".

    `cobertura` recibe el hueco cuando el sensor no pudo mirar. Antes eso era un
    SystemExit, o sea que una base inalcanzable mataba tambien la revision del
    correo y no salia ningun aviso. Ahora el sensor se declara ciego, el otro
    sigue, y el bloque sale con `cobertura.whatsapp:false`.
    """
    ahora = ahora or datetime.now(timezone.utc)
    vig = cfg.get("vigilancia")
    if not vig:
        raise SystemExit("la config no trae seccion 'vigilancia'")
    huecos = cobertura if cobertura is not None else []
    vistos = estados if estados is not None else []

    def anota(texto, falla=True):
        huecos.append({"texto": texto, "falla": falla, "sensor": "whatsapp"})

    # UN VIGIA, VARIOS PUENTES (25-ago). El puente de `vigilancia` sigue siendo
    # el default, pero un chat puede declarar el suyo: los del despacho viven en
    # el puente de soporte y los del operador en el personal, y buscar un JID en
    # la base equivocada devuelve "sin mensajes", que es indistinguible de "ya
    # contestaron". Ese silencio falso es justo lo que este vigia existe para
    # evitar, asi que la base se elige por chat, no por archivo.
    nombre_puente = vig.get("puente", "soporte")
    conexiones = {}

    def abrir(nombre):
        """Conexion de solo lectura al puente `nombre`, o None si esta ciego.

        Cachea por nombre, incluido el fallo: un puente roto anota su hueco una
        sola vez aunque lo compartan cinco chats.
        """
        if nombre in conexiones:
            return conexiones[nombre]
        conexiones[nombre] = None
        puente = (cfg.get("puentes") or {}).get(nombre)
        if not puente or not puente.get("db"):
            anota(f"sensor de WhatsApp: la config no describe el puente "
                  f"{nombre!r}")
            return None
        db = Path(os.path.expanduser(puente["db"]))
        if not db.exists():
            anota(f"sensor de WhatsApp: no existe la base del puente {db}")
            return None
        try:
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            c.execute("SELECT 1 FROM messages LIMIT 1")
        except sqlite3.Error as e:
            anota(f"sensor de WhatsApp: no pude leer la base del puente "
                  f"{nombre!r} ({e})")
            return None
        conexiones[nombre] = c
        return c

    umbral = timedelta(minutes=int(vig.get("umbral_minutos", 20)))
    silencios = []

    # TODOS LOS CHATS (2026-10-03). Una lista escrita a mano se queda corta el dia
    # que llega un chat nuevo, y ese chat es invisible hasta que alguien se acuerda
    # de agregarlo: se encontraron cuatro chats con mensajes de clientes que nunca
    # entraron a la lista, uno con 54 dias de silencio. Con `vigilancia.todos: true`
    # el vigia cubre, ademas de la lista, todo chat que haya recibido al menos un
    # mensaje entrante (sin entrantes no hay nadie esperando), grupos incluidos.
    #   - `todos_puentes`: puentes que se recorren (por omision, solo el de
    #     `vigilancia.puente`). Ojo con el personal: cientos de chats viejos.
    #   - Fuera siempre: difusiones (`@broadcast`, estados) y canales
    #     (`@newsletter`), que no se contestan; el numero `propio` del puente
    #     (se comparan solo sus digitos, venga como numero o como JID); y
    #     `vigilancia.excluir`. Sin ventana de tiempo a proposito: comparar
    #     timestamps del puente como texto esconde chats vivos.
    # La lista explicita sigue mandando en etiqueta, cliente y puente; lo
    # descubierto sale como "chat sin etiqueta" para que alguien lo nombre. La
    # deduplicacion va por (jid, puente): el mismo JID en otro puente es otra
    # conversacion.
    # Sin `todos`, una config sin `chats` sigue reventando a la vista (KeyError),
    # en vez de dejar un vigia que corre sin mirar nada.
    chats = list(vig.get("chats") or []) if vig.get("todos") else list(vig["chats"])
    # ONE PERSON, SEVERAL NUMBERS (27-oct). A contact can write to more than one
    # bridge with the same JID and get the answer through the other one. As two
    # separate conversations, the copy that got no answer in ITS bridge alarms
    # forever, and leaving it off the list makes `todos` rediscover it as an
    # unlabeled chat. `puentes: [a, b]` watches the chat on every listed bridge,
    # and an outgoing message on any of them closes the wait on all of them.
    # `puentes` wins over `puente` when both are present. A non-list value is a
    # config error: iterating a string would watch one bridge per character.
    expandidos = []
    for c in chats:
        lista = c.get("puentes")
        if not lista:
            expandidos.append(c)
            continue
        if not isinstance(lista, list):
            anota(f"sensor de WhatsApp: 'puentes' del chat {c.get('jid')!r} "
                  f"debe ser una lista, no {type(lista).__name__}")
            continue
        for p in lista:
            expandidos.append({**c, "puente": p,
                               "_gemelos": [g for g in lista if g != p]})
    chats = expandidos
    if vig.get("todos"):
        conocidos = {(c["jid"], c.get("puente", nombre_puente)) for c in chats}
        excluir = set(vig.get("excluir") or [])
        for nombre in vig.get("todos_puentes") or [nombre_puente]:
            con = abrir(nombre)
            if con is None:
                continue
            propio = re.sub(r"\D", "", str(((cfg.get("puentes") or {}).get(nombre)
                                             or {}).get("propio") or "").split("@", 1)[0])
            filas = con.execute(
                "SELECT DISTINCT chat_jid FROM messages WHERE is_from_me = 0 "
                "AND chat_jid IS NOT NULL ORDER BY chat_jid").fetchall()
            for (jid,) in filas:
                if (jid, nombre) in conocidos or jid in excluir:
                    continue
                if jid.endswith(("@broadcast", "@newsletter")):
                    continue
                if propio and re.sub(r"\D", "", jid.split("@", 1)[0]) == propio:
                    continue
                conocidos.add((jid, nombre))
                chats.append({"jid": jid, "quien": f"chat sin etiqueta ({jid})",
                              "cliente": "Sin etiquetar", "canal": "whatsapp",
                              "puente": nombre})

    n0 = len(vistos)
    for chat in chats:
        jid, quien = chat["jid"], chat.get("quien", "chat")
        # Ciego no es sano: si su puente no abre, el chat NO se anota como
        # vigilado, para que el tablero lo pinte como hueco de cobertura.
        con = abrir(chat.get("puente", nombre_puente))
        if con is None:
            continue
        cliente = chat.get("cliente") or quien
        canal = chat.get("canal") or "whatsapp"

        def sano():
            vistos.append(estado_vigilado(cliente, canal, jid, quien,
                                          prueba=chat.get("prueba")))

        ent = ultimo(con, jid, True)
        if not ent:
            sano()
            continue

        # El reloj arranca en el PRIMER entrante sin contestar, no en el ultimo.
        # Ver `espera_abierta`: medir desde el ultimo hacia que insistir apagara
        # la alarma.
        t_otro = None
        for g in chat.get("_gemelos") or []:
            cg = abrir(g)
            sal_g = ultimo(cg, jid, False) if cg is not None else None
            if sal_g:
                ts = parse_ts(sal_g[1])
                if t_otro is None or ts > t_otro:
                    t_otro = ts
        primero, cuantos = espera_abierta(con, jid, t_otro)
        if not primero:
            # Lo ultimo del chat es nuestro: no hay nadie esperando.
            sano()
            continue

        t_ent = parse_ts(primero[1])
        espera = ahora - t_ent
        if espera < umbral:
            # Aun no vence el umbral: nadie lleva esperando de mas, asi que va
            # como sano. Reportar los minutos aqui pintaria de ambar cualquier
            # mensaje recien llegado y el tablero seria ruido.
            sano()
            continue

        # Un acuse de recibo cierra la conversacion; nadie esta esperando. Se
        # mira el ULTIMO entrante a proposito: lo que cuenta para cerrar es la
        # ultima palabra de la persona, no la primera.
        if es_acuse(ent[3], ent[2]):
            sano()
            continue

        minutos = int(espera.total_seconds() // 60)
        desde = t_ent.isoformat(timespec="seconds")
        # Se muestra el mensaje que ARRANCO la espera, que es el que nadie
        # contesto. Los que vinieron despues se cuentan, porque insistir es
        # parte del dato: dice que la persona sigue ahi.
        cuerpo = f"[{primero[2]}]" if primero[2] else (primero[3] or "").replace("\n", " ")
        cuerpo = cuerpo[:160]
        if cuantos > 1:
            cuerpo += f"  (+{cuantos - 1} mensaje(s) suyos despues, sin respuesta)"
        silencios.append({
            # El id es el del ULTIMO entrante: si la persona manda otro mensaje
            # y sigue sin respuesta, eso es un silencio que vale otro aviso.
            "id": ent[0],
            "quien": quien,
            "cliente": cliente,
            "canal": canal,
            "minutos": minutos,
            "desde": desde,
            "texto": cuerpo,
        })
        vistos.append(estado_vigilado(cliente, canal, jid, quien, minutos,
                                      desde, chat.get("prueba")))

    # One person on several bridges is ONE watched entry for the dashboard: the
    # receiver merges readings by id, so two rows with the same id let a healthy
    # reading overwrite a silent one. Collapse them keeping the worst state.
    unicos = {}
    for e in vistos[n0:]:
        prev = unicos.get(e["id"])
        if prev is None or (e["silencio_min"] or -1) > (prev["silencio_min"] or -1):
            unicos[e["id"]] = e
    vistos[n0:] = list(unicos.values())

    for c in conexiones.values():
        if c is not None:
            c.close()
    return silencios


# ---------------------------------------------------------------- correo ---
# SEGUNDO SENSOR, MISMO VIGIA. Antes el correo no tenia ninguna vigilancia
# durable: la unica forma de enterarse era que alguien preguntara, y el 5-ago
# eso costo dos correos del cliente sin leer durante dos dias porque murieron
# con la sesion que los vigilaba. WhatsApp ya estaba resuelto aqui; el correo
# entra por la misma puerta en vez de por un script aparte, porque la pregunta
# del operador no es "¿contesto por WhatsApp?" sino "¿contesto el cliente?".


def fuente_gmail():
    """De donde sale la credencial. Un valor raro REVIENTA, no cae a un default.

    Mismo criterio que `canal_activo`: si un typo (`secretmanager`) cayera a
    `archivos` en la instancia, el vigia se veria corriendo y el sensor de
    correo estaria apagado, que es exactamente el punto ciego que esto cierra.
    """
    f = os.environ.get("WA_VIGIA_GMAIL", "archivos").strip().lower()
    if f not in FUENTES_GMAIL:
        raise SystemExit(f"WA_VIGIA_GMAIL={f!r} no existe. "
                         f"Validos: {', '.join(FUENTES_GMAIL)}")
    return f


def secreto_aws(nombre, region, corredor=None):
    """Lee un secreto con el rol de la instancia y lo devuelve EN MEMORIA.

    Sale por el `aws` de la CLI, igual que la publicacion a SNS, porque en la
    instancia no hay boto3 y el rol ya viaja en el metadata service. El valor
    nunca se escribe: se pide, se parsea y vive en la variable el rato que dura
    la corrida. Si `aws` falla, se levanta el error TAL CUAL lo dijo AWS, que
    es lo que distingue "no existe el secreto" de "no tengo permiso".
    """
    cmd = ["aws", "secretsmanager", "get-secret-value", "--region", region,
           "--secret-id", nombre, "--query", "SecretString", "--output", "text"]
    corredor = corredor or (lambda c: subprocess.run(
        c, capture_output=True, text=True, timeout=60))
    r = corredor(cmd)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip().replace("\n", " ")[:300]
                           or f"aws salio {r.returncode}: {shlex.join(cmd[:5])}")
    return json.loads(r.stdout)


def credenciales_gmail(secretos=None, lector=None):
    """(credenciales, claves OAuth) desde disco o desde Secrets Manager.

    `secretos` es el bloque `vigilancia.correo.secretos` de la config. Cuando
    viene, manda Secrets Manager y el disco NO se toca. Los nombres viven en la
    config y no aqui porque llevan el prefijo de la cuenta y este archivo es
    publico.
    """
    if not secretos:
        return (json.loads(GMAIL_CRED.read_text(encoding="utf-8")),
                json.loads(GMAIL_KEYS.read_text(encoding="utf-8")))
    lector = lector or secreto_aws
    region = secretos["region"]
    return (lector(secretos["credenciales"], region),
            lector(secretos["claves"], region))


def motivo_http(e):
    """Motivo legible de un rechazo. El cuerpo de un ERROR no trae token.

    Sin esto, un refresh_token caducado llega al aviso como "HTTP Error 400:
    Bad Request", que no le dice al operador que tiene que volver a autorizar.
    Google si lo dice, en el cuerpo: `invalid_grant`, `Token has been expired
    or revoked`.
    """
    try:
        cuerpo = e.read().decode("utf-8", "replace").strip().replace("\n", " ")
    except Exception:
        cuerpo = ""
    return f"{getattr(e, 'code', '?')} {getattr(e, 'reason', e)} {cuerpo}".strip()[:300]


# Google's token endpoint answers 500/503 "internal_failure" a few times a day.
# That is its outage, not a rejected credential, and it clears in seconds; one
# such blip used to mark the whole watcher DEGRADADO. 5xx is retried after these
# pauses; 4xx (invalid_grant and the like) is never retried, it needs the operator.
PAUSAS_TOKEN_S = (2, 8)


def token_gmail(secretos=None, lector=None, dormir=None):
    """access_token fresco desde el refresh_token. Nunca lo imprime."""
    import time
    dormir = dormir or time.sleep
    cred, keys = credenciales_gmail(secretos, lector)
    inst = keys.get("installed") or keys.get("web") or keys
    datos = urllib.parse.urlencode({
        "client_id": inst["client_id"], "client_secret": inst["client_secret"],
        "refresh_token": cred["refresh_token"], "grant_type": "refresh_token",
    }).encode()
    intentos = len(PAUSAS_TOKEN_S) + 1
    for n in range(intentos):
        try:
            with urllib.request.urlopen("https://oauth2.googleapis.com/token",
                                        data=datos, timeout=30) as r:
                return json.loads(r.read().decode())["access_token"]
        except urllib.error.HTTPError as e:
            if 500 <= getattr(e, "code", 0) < 600 and n < intentos - 1:
                dormir(PAUSAS_TOKEN_S[n])
                continue
            # Se convierte a RuntimeError A PROPOSITO, con el motivo dentro: quien
            # llama lo anota en la cobertura y el operador lee "invalid_grant" en
            # el aviso en vez de un 400 pelado que no le dice que hacer.
            tras = f" (tras {n + 1} intentos)" if n else ""
            raise RuntimeError(
                f"Google rechazo el refresh_token{tras}: {motivo_http(e)}") from None


def gmail_get(ruta, at, **params):
    url = f"{GMAIL_API}/{ruta}"
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {at}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


# El equivalente de ACUSES para el correo. Un "estare fuera de la oficina" no
# espera respuesta, y avisar por el entrena al operador a ignorar el vigia,
# que es la unica forma real de que este mecanismo muera. Se descubrio en la
# primera corrida real: el segundo aviso fue un autorespondedor.
FRASES_AUTO = (
    "fuera de la oficina", "out of office", "estare fuera",
    "estaré fuera", "automatic reply", "respuesta automatica",
    "respuesta automática", "de vacaciones", "no leo este correo",
)


def es_autorespuesta(cabeceras, extracto):
    """True si el ultimo mensaje del hilo lo escribio una maquina.

    Doble via, igual que el filtro de acuses: la cabecera estandar cuando el
    servidor la pone, y la frase cuando no. Outlook no siempre manda
    Auto-Submitted, asi que la cabecera sola deja pasar la mitad.
    """
    auto = (cabeceras.get("auto-submitted") or "").lower()
    if auto and auto != "no":
        return True
    if (cabeceras.get("x-autoreply") or cabeceras.get("x-autorespond")):
        return True
    if "auto_reply" in (cabeceras.get("precedence") or "").lower():
        return True
    t = (extracto or "").lower()
    return any(f in t for f in FRASES_AUTO)


DESCARTADOS = {"TRASH", "SPAM"}


SERIE_CALENDARIO = "x-ms-exchange-calendar-series-instance-id"
ASUNTOS_INVITACION = ("invitation:", "updated invitation:", "invitación:",
                      "invitación actualizada:")


def es_invitacion(msg):
    """True when the headers say this is a meeting request, not just a mail
    with an .ics attached. A question that carries a calendar file must still
    count as waiting: that false green is the worst failure of this sentry.
    Exchange stamps meeting requests with a calendar series id (measured Oct 9:
    present on both invites, absent on normal mails with attachments); Google
    Calendar invites start their subject with "Invitation:"."""
    cab = {h["name"].lower(): h["value"]
           for h in (msg.get("payload") or {}).get("headers", [])}
    if cab.get(SERIE_CALENDARIO):
        return True
    return cab.get("subject", "").strip().lower().startswith(ASUNTOS_INVITACION)


def sin_descartados(msgs, invitaciones=frozenset()):
    """The thread without the client mails nobody waits on: those sent to Trash
    or Spam, and calendar invitations (their ids in `invitaciones`). A reply of
    mine stays even when trashed: it was delivered, so it still proves the
    thread was answered."""
    salida = []
    for m in msgs or []:
        etiquetas = set(m.get("labelIds") or [])
        if "SENT" in etiquetas:
            salida.append(m)
        elif not DESCARTADOS & etiquetas and m.get("id") not in invitaciones:
            salida.append(m)
    return salida


def arranca_hilo(msgs):
    """(mensaje donde arranco la espera, cuantos pendientes) de un hilo.

    Mismo arreglo que en WhatsApp: la espera empieza en el PRIMER correo sin
    contestar, no en el ultimo. Midiendo desde el ultimo, un cliente que manda
    tres correos seguidos reiniciaba el reloj tres veces, y el hilo mas
    insistente era justo el que menos avisaba.

    Se saca aparte de `hilos_gmail` para poder probarlo sin red: la version de
    adentro solo se ejercitaba llamando a Gmail, o sea nunca.
    """
    pendientes = []
    for m in reversed(msgs or []):
        if "SENT" in (m.get("labelIds") or []):
            break
        pendientes.append(m)
    if pendientes:
        return pendientes[-1], len(pendientes)
    return (msgs[-1] if msgs else None), 0


def hilos_gmail(remitente, dias, secretos=None):
    """Hilos con correo de ese remitente. Devuelve (id, ultimo_de_ellos, ts_ms).

    Se mira el HILO, no el mensaje suelto, por la misma razon que en WhatsApp:
    si lo ultimo del hilo es mio, nadie esta esperando. Un mensaje entrante con
    respuesta posterior no es silencio.
    """
    at = token_gmail(secretos)
    # `in:all` does NOT leave out Trash and Spam on the API (measured Oct 9:
    # 23 of the 25 results for one sender were in Trash). A trashed mail is a
    # handled mail, and it also ate the 25 slots a real mail needed.
    q = f"in:all -in:trash -in:spam newer_than:{dias}d from:{remitente}"
    d = gmail_get("messages", at, q=q, maxResults=25)
    hilos = {}
    for m in d.get("messages") or []:
        hilos[m["threadId"]] = None
    # A calendar invitation asks for an RSVP, not an email reply. The metadata
    # view does not show MIME parts, but search does: `filename:ics` gives the
    # candidates, and `es_invitacion` keeps only real meeting requests. This
    # search is an enrichment: if it fails, nothing is dropped (an extra alert
    # is better than a blind sender).
    try:
        inv = gmail_get("messages", at, q=f"{q} filename:ics", maxResults=25)
        candidatas = {m["id"] for m in inv.get("messages") or []}
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"AVISO: sin filtro de invitaciones para {remitente}: {e}",
              file=sys.stderr)
        candidatas = set()
    salida = []
    for tid in hilos:
        th = gmail_get(f"threads/{tid}", at, format="metadata",
                       metadataHeaders=["Auto-Submitted", "Subject",
                                        "X-MS-Exchange-Calendar-Series-Instance-Id"])
        crudos = th.get("messages") or []
        invitaciones = {m["id"] for m in crudos
                        if m.get("id") in candidatas and es_invitacion(m)}
        msgs = sin_descartados(crudos, invitaciones)
        if not msgs:
            continue
        ultimo_msg = msgs[-1]
        cab = {h["name"].lower(): h["value"]
               for h in ultimo_msg.get("payload", {}).get("headers", [])}
        # SENT en las etiquetas es la senal fiable de "lo mande yo". El header
        # From se puede parecer al mio por alias y no distingue.
        mio = "SENT" in (ultimo_msg.get("labelIds") or [])
        arranca, cuantos = arranca_hilo(msgs)
        salida.append({
            "hilo": tid,
            "id": ultimo_msg["id"],
            "mio": mio,
            "auto": es_autorespuesta(cab, ultimo_msg.get("snippet") or ""),
            "ts": int(arranca.get("internalDate", 0)),
            "cuantos": cuantos,
            "extracto": (arranca.get("snippet") or "").replace("\n", " ")[:160],
        })
    return salida


def revisa_correo(cfg, ahora=None, buscador=None, cobertura=None, fuente=None,
                  estados=None):
    """Silencios de correo. `buscador` se inyecta para probar sin red.

    `cobertura` es una lista donde se ANOTA cada hueco, y cada hueco dice si es
    una FALLA o no. La diferencia importa: "esta casa no vigila correo" es una
    decision de configuracion y solo se reporta; "no pude leer la credencial" o
    "Google me rechazo" es una falla y por si sola tiene que sacar un aviso.
    Devolver [] sin decir por que es lo que convierte un sensor apagado en un
    falso verde.
    """
    ahora = ahora or datetime.now(timezone.utc)
    huecos = cobertura if cobertura is not None else []
    vistos = estados if estados is not None else []

    def anota(texto, falla=True):
        huecos.append({"texto": texto, "falla": falla, "sensor": "correo"})

    correo = (cfg.get("vigilancia") or {}).get("correo")
    if not correo:
        anota("sensor de correo: no configurado en esta casa", falla=False)
        return []

    secretos = correo.get("secretos")
    if buscador is None:
        # Sin este corte, cada remitente reventaria por separado y el motivo
        # real (no hay credencial) quedaria repartido en N lineas de ruido.
        if (fuente or fuente_gmail()) == "secretsmanager":
            if not secretos:
                anota("sensor de correo: SALTADO, WA_VIGIA_GMAIL=secretsmanager "
                      "pero la config no trae vigilancia.correo.secretos")
                return []
        else:
            secretos = None
            if not (GMAIL_CRED.exists() and GMAIL_KEYS.exists()):
                anota("sensor de correo: SALTADO, no hay credenciales de Gmail "
                      "en disco")
                return []
        buscador = lambda direccion, dias: hilos_gmail(direccion, dias, secretos)
    umbral = timedelta(minutes=int(correo.get("umbral_minutos", 240)))
    dias = int(correo.get("dias", 3))

    silencios = []
    for rem in correo.get("remitentes", []):
        etiqueta = rem.get("quien") if isinstance(rem, dict) else rem
        direccion = rem.get("de") if isinstance(rem, dict) else rem
        cliente = (rem.get("cliente") if isinstance(rem, dict) else None) or etiqueta
        canal = (rem.get("canal") if isinstance(rem, dict) else None) or "correo"
        marca = rem.get("prueba") if isinstance(rem, dict) else None
        try:
            hilos = buscador(direccion, dias)
        except (urllib.error.URLError, urllib.error.HTTPError, OSError,
                RuntimeError, KeyError, ValueError) as e:
            # Un fallo de red NO puede tumbar la revision de WhatsApp. Se avisa
            # como ruido y se sigue; callar aqui haria que "no hay correo nuevo"
            # y "no pude mirar el correo" se vieran igual, que es lo peor.
            # Y este remitente NO entra al bloque: decir "sano" de lo que no se
            # pudo mirar es el falso verde que el bloque vino a evitar.
            print(f"AVISO: no se pudo revisar el correo de {direccion}: {e}")
            anota(f"sensor de correo: no pude revisar {direccion} ({e})")
            continue
        # Un remitente puede traer varios hilos callados. El bloque lleva UNA
        # linea por remitente, con el silencio mas viejo, porque el tablero es
        # por cliente y no por hilo. Los avisos si van uno por hilo.
        peor_min, peor_desde = None, None
        for h in hilos:
            if h["mio"] or h.get("auto"):
                continue
            t = datetime.fromtimestamp(h["ts"] / 1000, timezone.utc)
            espera = ahora - t
            if espera < umbral:
                continue
            minutos = int(espera.total_seconds() // 60)
            desde = t.isoformat(timespec="seconds")
            if peor_min is None or minutos > peor_min:
                peor_min, peor_desde = minutos, desde
            texto = h["extracto"]
            if int(h.get("cuantos") or 1) > 1:
                texto += (f"  (+{int(h['cuantos']) - 1} correo(s) suyos "
                          "despues, sin respuesta)")
            silencios.append({
                "id": h["id"],
                "quien": f"{etiqueta} (correo)",
                "cliente": cliente,
                "canal": canal,
                "minutos": minutos,
                "desde": desde,
                "texto": texto,
            })
        vistos.append(estado_vigilado(cliente, canal, direccion, etiqueta,
                                      peor_min, peor_desde, marca))
    return silencios


def lee_estado():
    """El archivo de anti-repeticion. Lee el formato viejo (lista) y el nuevo.

    Nacio como una lista pelada de ids avisados y ahora guarda tambien cuando
    salio el ultimo pulso. Se aceptan los dos para que una actualizacion no
    borre la memoria y vuelva a gritar todo lo ya avisado.
    """
    try:
        d = json.loads(ESTADO.read_text(encoding="utf-8"))
    except Exception:
        return {"avisados": [], "pulso": None}
    if isinstance(d, list):
        return {"avisados": d, "pulso": None}
    if isinstance(d, dict):
        return {"avisados": list(d.get("avisados") or []),
                "pulso": d.get("pulso")}
    return {"avisados": [], "pulso": None}


def guarda_estado(estado):
    ESTADO.parent.mkdir(parents=True, exist_ok=True)
    # Se conservan los ultimos 200 para que el archivo no crezca sin fin.
    ESTADO.write_text(json.dumps({"avisados": list(estado["avisados"])[-200:],
                                  "pulso": estado.get("pulso")}))


def toca_pulso(ahora=None, minutos=None):
    """True si toca republicar el estado completo aunque no haya novedad.

    Sin esto el tablero solo tiene datos cuando algo falla, y un tablero que
    solo sabe de fallas no pinta verdes: pinta grises. El intervalo NO es el
    del timer a proposito, porque un aviso cada 5 minutos se vuelve ruido.
    """
    ahora = ahora or datetime.now(timezone.utc)
    minutos = int(os.environ.get("WA_VIGIA_PULSO_MIN", minutos or PULSO_MIN))
    ultimo_pulso = lee_estado().get("pulso")
    if not ultimo_pulso:
        return True
    try:
        t = datetime.fromisoformat(ultimo_pulso)
    except ValueError:
        return True
    if not t.tzinfo:
        t = t.replace(tzinfo=timezone.utc)
    return (ahora - t) >= timedelta(minutes=minutos)


def marca_pulso(ahora=None):
    estado = lee_estado()
    estado["pulso"] = (ahora or datetime.now(timezone.utc)).isoformat(
        timespec="seconds")
    guarda_estado(estado)


# Peldaños de insistencia, en minutos de espera. El anti-repeticion va por
# clave, y la clave lleva el peldaño pegado: al cruzar uno cambia la clave y el
# mismo silencio vuelve a ser NUEVO. Sin esto un pendiente avisado una vez se
# callaba para siempre mientras el cliente no volviera a escribir, y una espera
# de 7 dias pesaba igual que una de 20 minutos, o sea cero.
ESCALONES_MIN = (60, 240, 1440)   # 1 h, 4 h, 1 dia
DIA_MIN = 1440


def escalon(minutos):
    """Peldaño de insistencia de una espera de `minutos`. 0 = recien vencida.

    Sube en 1 h, 4 h y 24 h, y de ahi en adelante uno por dia. Los primeros
    peldaños van juntos porque es cuando todavia se puede salvar la respuesta;
    despues del primer dia insistir cada hora solo entrena a ignorar el aviso.
    """
    m = max(0, int(minutos or 0))
    n = sum(1 for e in ESCALONES_MIN if m >= e)
    if m >= DIA_MIN:
        n += (m - DIA_MIN) // DIA_MIN
    return n


def sin_avisar(ids):
    """Los que todavia no se han avisado. Un mensaje nuevo si vuelve a avisar."""
    visto = set(lee_estado()["avisados"])
    return [i for i in ids if i not in visto]


def marca_avisados(ids):
    """Apunta que ya salio el aviso de esos ids.

    Va SEPARADO de `sin_avisar` a proposito. Cuando las dos cosas pasaban
    juntas, un aviso que fallaba al salir dejaba el id marcado igual y ese
    silencio no se volvia a avisar NUNCA: el vigia se comia la unica alerta
    que importaba y se veia verde. Ahora se marca despues de que el aviso
    salio, asi que un fallo de canal se reintenta en la siguiente vuelta.
    """
    if not ids:
        return
    estado = lee_estado()
    estado["avisados"] = list(set(estado["avisados"]) | set(ids))
    guarda_estado(estado)


# ----------------------------------------------------------------- avisos ---
# Dos canales, un solo concepto. En la laptop el correo lo manda systemd por
# OnFailure (ahi vive el OAuth), asi que "avisar" es salir con error. En la
# instancia no hay OAuth ni debe haberlo, y el aviso se publica en el tema de
# SNS que el canario de Cloudflare tiene suscrito: la alerta sale del plano que
# se esta vigilando antes de que ese plano pueda tragarsela.


def canal_activo():
    """Canal elegido por entorno. Un valor raro REVIENTA, no cae a un default.

    Si un typo (`WA_VIGIA_CANAL=canaro`) cayera a `gmail` en la instancia, el
    vigia se veria corriendo y el aviso no saldria de ahi jamas: el peor modo
    de fallo posible para un vigia.
    """
    canal = os.environ.get("WA_VIGIA_CANAL", "gmail").strip().lower()
    if canal not in CANALES:
        raise SystemExit(
            f"WA_VIGIA_CANAL={canal!r} no existe. Validos: {', '.join(CANALES)}")
    return canal


def texto_cobertura(cobertura):
    """Una linea siempre, tambien cuando no falto nada."""
    if not cobertura:
        return "Cobertura: completa (WhatsApp + correo)."
    return "Cobertura REDUCIDA:\n" + "\n".join(
        f"  - {c['texto']}" for c in cobertura)


def id_degradacion(cobertura, ahora=None):
    """Id del aviso por sensor caido. None cuando ningun hueco es falla.

    Existe porque un sensor muerto tenia que coincidir con un silencio de
    WhatsApp para que alguien se enterara: sin silencios el vigia salia con 0 y
    la degradacion se quedaba en el journal, que nadie lee. Un sensor apagado
    ES la noticia.

    Lleva la FECHA para que vuelva a gritar cada dia mientras siga roto, y se
    le quitan los digitos al texto para que un id o un numero que cambia entre
    corridas no lo convierta en un aviso cada 5 minutos.
    """
    fallas = sorted(c["texto"] for c in cobertura if c.get("falla"))
    if not fallas:
        return None
    estable = "|".join("".join("#" if ch.isdigit() else ch for ch in f)
                       for f in fallas)
    ahora = ahora or datetime.now(timezone.utc)
    firma = hashlib.sha256(estable.encode()).hexdigest()[:10]
    return f"cobertura:{ahora:%Y-%m-%d}:{firma}"


NOMBRES_CANAL = {"whatsapp": ("chat", "chats"),
                 "correo": ("correo", "correos")}


def agrupa_silencios(silencios):
    """'Dragon (4 correos), Despacho (1 chat)'.

    Antes el asunto repetia la etiqueta por cada hallazgo, asi que cuatro
    correos del mismo remitente salian como cuatro veces el mismo nombre y el
    asunto no cabia ni decia nada. Se agrupa por CLIENTE, que es la unidad que
    le importa al operador, y dentro por canal. El orden es el de aparicion:
    lo primero que se encontro va primero.
    """
    orden, cuenta = [], {}
    for s in silencios:
        cliente = s.get("cliente") or s.get("quien") or "sin nombre"
        canal = s.get("canal") or "whatsapp"
        if cliente not in cuenta:
            orden.append(cliente)
            cuenta[cliente] = {}
        cuenta[cliente][canal] = cuenta[cliente].get(canal, 0) + 1
    partes = []
    for cliente in orden:
        trozos = []
        for canal, n in cuenta[cliente].items():
            uno, varios = NOMBRES_CANAL.get(canal, ("aviso", "avisos"))
            trozos.append(f"{n} {uno if n == 1 else varios}")
        partes.append(f"{cliente} ({', '.join(trozos)})")
    return ", ".join(partes)


def abiertos(estados):
    """Los vigilados que traen un silencio en pie, ya avisado o no."""
    return [e for e in (estados or []) if e.get("silencio_min") is not None]


def asunto_aviso(silencios, cobertura, estados=None):
    """El asunto tiene que decir QUE pasa sin abrir el cuerpo."""
    if silencios:
        return "Octorato: sin respuesta en " + agrupa_silencios(silencios)
    fallas = [c["texto"] for c in cobertura if c.get("falla")]
    if fallas:
        return "Octorato: vigia DEGRADADO, " + "; ".join(fallas)
    # Publicacion de pulso. "Nuevo" y "abierto" no son lo mismo: un silencio ya
    # avisado sigue abierto, y decir "ningun silencio" mientras el bloque
    # reporta 6770 minutos seria contradecirse en el mismo mensaje.
    espera = abiertos(estados)
    if espera:
        return ("Octorato: vigia OK, sin aviso nuevo, sigue esperando "
                + agrupa_silencios(espera))
    return (f"Octorato: vigia OK, {len(estados or [])} vigilado(s), "
            "ningun silencio abierto")


def cuerpo_aviso(silencios, cobertura, host, estados=None, ahora=None):
    """El texto que lee el operador MAS el bloque que lee el tablero.

    El bloque va SIEMPRE y va AL FINAL: el receptor lo busca por la marca y
    parsea todo lo que sigue, asi que nada puede ir despues.
    """
    if silencios:
        lineas = [f"Vigia de silencio en {host}.",
                  f"{len(silencios)} silencio(s) nuevo(s) sin respuesta.", ""]
    elif any(c.get("falla") for c in cobertura):
        # Este aviso sale por la degradacion, no por un silencio. Decirlo asi
        # evita que se lea como "todo bien, cero silencios".
        lineas = [f"Vigia de silencio en {host}.",
                  "Sin silencios nuevos, pero el vigia NO pudo mirar todo. "
                  "Lo que sigue no es una revision completa.", ""]
    elif abiertos(estados):
        lineas = [f"Vigia de silencio en {host}.",
                  "Sin silencios NUEVOS, pero lo ya avisado sigue abierto. "
                  "El detalle por cliente va en el bloque de abajo.", ""]
    else:
        lineas = [f"Vigia de silencio en {host}.",
                  "Ningun silencio abierto. Va el estado completo para que el "
                  "tablero pueda pintar un verde con dato fresco.", ""]
    for s in silencios:
        lineas.append(f"- {s['quien']}: {s['minutos']} min desde {s['desde']}")
        lineas.append(f"    {s['texto']}")
    lineas += ["", texto_cobertura(cobertura), "",
               bloque_canario(estados, cobertura, ahora, host)]
    return "\n".join(lineas)


def cobertura_bloque(cobertura):
    """Que sensores alcanzaron a mirar, en la forma que espera el receptor.

    Un hueco de cualquier tipo apaga su sensor, tambien el que no es falla:
    "esta casa no vigila correo" no es una averia, pero tampoco es haber
    mirado, y el tablero no puede leerlo como si lo fuera.
    """
    caidos = {c.get("sensor", "correo") for c in cobertura}
    return {"whatsapp": "whatsapp" not in caidos,
            "correo": "correo" not in caidos,
            "nota": "; ".join(c["texto"] for c in cobertura)}


def bloque_canario(estados, cobertura, ahora=None, host=None):
    """La marca y el JSON en UNA linea. Contrato con el receptor."""
    ahora = ahora or datetime.now(timezone.utc)
    datos = {
        "emisor": host or os.uname().nodename,
        "ts": ahora.isoformat(timespec="seconds"),
        "cobertura": cobertura_bloque(cobertura or []),
        "chats": list(estados or []),
    }
    return MARCA_BLOQUE + "\n" + json.dumps(datos, separators=(",", ":"))


def publica_sns(tema, asunto, cuerpo, corredor=None):
    """Publica en SNS con el rol de la instancia. Sin credenciales en disco.

    La region sale del propio ARN (campo 4) en vez de una constante: un tema
    que se mueva de region no puede dejar el aviso apuntando a la vieja.
    """
    partes = tema.split(":")
    if len(partes) < 6 or partes[0] != "arn":
        raise RuntimeError(f"ARN de tema mal formado: {tema!r}")
    # SNS: el asunto es ASCII imprimible, sin saltos, maximo 100.
    asunto = "".join(c if 32 <= ord(c) < 127 else " " for c in asunto)[:99]
    cmd = ["aws", "sns", "publish", "--region", partes[3], "--topic-arn", tema,
           "--subject", asunto, "--message", cuerpo,
           "--query", "MessageId", "--output", "text"]
    corredor = corredor or (lambda c: subprocess.run(
        c, capture_output=True, text=True, timeout=60))
    r = corredor(cmd)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300]
                           or f"aws salio {r.returncode}: {shlex.join(cmd[:6])}")
    return r.stdout.strip()


def avisa_canario(cfg, silencios, cobertura, host=None, corredor=None,
                  estados=None, ahora=None):
    """Publica el aviso donde el canario lo va a ver. Devuelve el MessageId."""
    tema = ((cfg.get("vigilancia") or {}).get("canario") or {}).get("tema")
    if not tema:
        raise RuntimeError(
            "falta vigilancia.canario.tema en la config (ARN del tema de SNS)")
    host = host or os.uname().nodename
    return publica_sns(tema, asunto_aviso(silencios, cobertura, estados),
                       cuerpo_aviso(silencios, cobertura, host, estados, ahora),
                       corredor)


def selftest():
    # Se declaran arriba porque el selftest los cambia por dobles para no salir
    # a la red ni a AWS: una prueba que llama a la nube deja de ser prueba.
    global ESTADO, secreto_aws
    fallos = []
    casos = 0
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "m.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, "
                    "is_from_me INT, timestamp TEXT, media_type TEXT, content TEXT)")
        ahora = datetime.now(timezone.utc)

        def mete(mid, jid, mio, hace_min, txt="hola"):
            t = (ahora - timedelta(minutes=hace_min)).astimezone()
            con.execute("INSERT INTO messages VALUES (?,?,?,?,?,?)",
                        (mid, jid, mio, t.isoformat(sep=" "), None, txt))

        # A: cliente escribio hace 45 min y nadie contesto  -> DEBE avisar
        mete("a1", "A", 0, 45, "me sigue sin abrir, que hago")
        # B: cliente escribio hace 45 min y se le contesto hace 5 -> NO avisa
        mete("b1", "B", 0, 45); mete("b2", "B", 1, 5)
        # C: cliente escribio hace 3 min, aun no vence el umbral -> NO avisa
        mete("c1", "C", 0, 3, "tengo una duda")
        # D: acuse de recibo viejo, nadie espera nada           -> NO avisa
        mete("d1", "D", 0, 900, "Enterada")
        # E: empieza como acuse pero SI pregunta                -> DEBE avisar
        mete("e1", "E", 0, 60, "gracias, pero me sigue marcando el mismo error")
        # F: una foto sin texto siempre pide algo               -> DEBE avisar
        t = (ahora - timedelta(minutes=60)).astimezone()
        con.execute("INSERT INTO messages VALUES (?,?,?,?,?,?)",
                    ("f1", "F", 0, t.isoformat(sep=" "), "image", None))
        # G: INSISTE. El ULTIMO entrante lleva 14 min (bajo el umbral) pero el
        # PRIMERO sin contestar lleva 23 (encima). El bug real: se media desde el
        # ultimo, asi que insistir apagaba la alarma y esto salia verde con una
        # persona esperando 23 minutos.       -> DEBE avisar, y con 23, no con 14
        mete("g1", "G", 1, 24, "ahorita te contesto")
        mete("g2", "G", 0, 23, "oye pregunta")
        mete("g3", "G", 0, 23, "usarias este perfume?")
        mete("g4", "G", 0, 15, "agrega al final...")
        mete("g5", "G", 0, 14, "cuentame un chiste")
        # H: varios entrantes seguidos, pero YA conteste al final -> NO avisa
        mete("h1", "H", 0, 90, "me falla el acceso")
        mete("h2", "H", 0, 80, "sigue igual?")
        mete("h3", "H", 1, 40, "ya quedo, pruebalo")
        con.commit(); con.close()

        cfg = {"puentes": {"p": {"db": str(db)}},
               "vigilancia": {"puente": "p", "umbral_minutos": 20,
                              "chats": [{"jid": c, "quien": c, "cliente": c,
                                         "canal": "whatsapp"}
                                        for c in "ABCDEFGH"]}}
        est_wa, cob_wa = [], []
        silencios_wa = revisa(cfg, ahora, est_wa, cob_wa)
        r = {s["quien"] for s in silencios_wa}
        casos += 8  # A..H, cada chat es un caso
        for chat, debia in (("A", True), ("B", False), ("C", False),
                            ("D", False), ("E", True), ("F", True),
                            ("G", True), ("H", False)):
            if (chat in r) != debia:
                fallos.append(
                    f"chat {chat}: {'debia avisar y callo' if debia else 'no debia avisar y grito'}")

        # ---- todos los chats, sin lista a mano -----------------------------
        # Con `todos` el vigia descubre los chats con entrantes. A va en la lista
        # explicita y SI avisa: debe salir una sola vez y con su etiqueta, nunca
        # repetido como "sin etiqueta". E esta excluido. El numero propio (escrito
        # como JID completo, como lo documenta la plantilla), una difusion y un
        # canal tienen entrantes pero no cuentan. F y G salen como "sin etiqueta".
        con = sqlite3.connect(db)
        t = (ahora - timedelta(minutes=45)).astimezone().isoformat(sep=" ")
        for mid, jid in (("p1", "5210000@s.whatsapp.net"), ("s1", "status@broadcast"),
                         ("n1", "999@newsletter")):
            con.execute("INSERT INTO messages VALUES (?,?,?,?,?,?)",
                        (mid, jid, 0, t, None, "aviso"))
        con.commit(); con.close()
        cfg_todos = {"puentes": {"p": {"db": str(db),
                                       "propio": "+52 10-000@s.whatsapp.net"}},
                     "vigilancia": {"puente": "p", "umbral_minutos": 20,
                                    "todos": True, "excluir": ["E"],
                                    "chats": [{"jid": "A", "quien": "A",
                                               "cliente": "A",
                                               "canal": "whatsapp"}]}}
        r_todos = Counter(s["quien"] for s in revisa(cfg_todos, ahora, [], []))
        esperado = Counter({"A": 1, "chat sin etiqueta (F)": 1,
                            "chat sin etiqueta (G)": 1})
        casos += 1
        if r_todos != esperado:
            fallos.append(f"todos: esperaba {dict(esperado)} y salio "
                          f"{dict(r_todos)}")

        # ---- un chat puede vivir en OTRO puente -----------------------------
        # El fallo que esto vigila es silencioso: con un solo puente global, un
        # chat del puente personal se buscaba en la base de soporte, no aparecia
        # ningun mensaje, y el vigia lo daba por contestado. Aqui el chat A vive
        # en una base APARTE, y su alarma solo suena si el sensor abrio ESA base.
        db2 = Path(tmp) / "otro-puente.db"
        con2 = sqlite3.connect(db2)
        con2.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, "
                     "is_from_me INT, timestamp TEXT, content TEXT, "
                     "media_type TEXT)")
        con2.execute(
            "INSERT INTO messages VALUES (?,?,?,?,?,?)",
            ("z1", "SOLO-EN-OTRO", 0,
             (ahora - timedelta(minutes=45)).isoformat(),
             "sigo esperando el desglose", ""))
        con2.commit(); con2.close()

        # El JID vive UNICAMENTE en la segunda base. Si el sensor cae al puente
        # global no encuentra nada y calla, que es exactamente el fallo vigilado.
        cfg_dos = {"puentes": {"p": {"db": str(db)}, "otro": {"db": str(db2)}},
                   "vigilancia": {"puente": "p", "umbral_minutos": 20,
                                  "chats": [{"jid": "SOLO-EN-OTRO",
                                             "quien": "A-lejos",
                                             "cliente": "A", "canal": "whatsapp",
                                             "puente": "otro"}]}}
        casos += 1
        est_dos, cob_dos = [], []
        r_dos = revisa(cfg_dos, ahora, est_dos, cob_dos)
        if not any(s["quien"] == "A-lejos" for s in r_dos):
            fallos.append("puente por chat: no leyo la base declarada en el "
                          "chat y el silencio paso por 'ya contestaron'")

        # ---- one person on two bridges (`puentes`) --------------------------
        # GEMELO-SI wrote on `p` 45 min ago and was answered 30 min ago on
        # `otro`: answered, no alarm, and `todos` must not rediscover it as an
        # unlabeled chat. GEMELO-NO was answered on `otro` BEFORE writing on
        # `p` (60 min ago): still waiting, so it must alarm. The negative case
        # is what proves the twin bridge does not silence everything.
        con = sqlite3.connect(db)
        for mid, jid in (("g1", "GEMELO-SI"), ("g2", "GEMELO-NO")):
            con.execute("INSERT INTO messages VALUES (?,?,?,?,?,?)",
                        (mid, jid, 0, (ahora - timedelta(minutes=45)).isoformat(),
                         "me ayudas con esto", ""))
        con.commit(); con.close()
        con2 = sqlite3.connect(db2)
        for mid, jid, m in (("h1", "GEMELO-SI", 30), ("h2", "GEMELO-NO", 60)):
            con2.execute("INSERT INTO messages VALUES (?,?,?,?,?,?)",
                         (mid, jid, 1, (ahora - timedelta(minutes=m)).isoformat(),
                          "respuesta", ""))
        con2.commit(); con2.close()
        cfg_gem = {"puentes": {"p": {"db": str(db)}, "otro": {"db": str(db2)}},
                   "vigilancia": {"puente": "p", "umbral_minutos": 20,
                                  "todos": True,
                                  "chats": [{"jid": j, "quien": j, "cliente": "G",
                                             "canal": "whatsapp",
                                             "puentes": ["p", "otro"]}
                                            for j in ("GEMELO-SI", "GEMELO-NO")]}}
        r_gem = Counter(s["quien"] for s in revisa(cfg_gem, ahora, [], []))
        casos += 1
        if r_gem.get("GEMELO-SI"):
            fallos.append("puentes: a reply on the twin bridge did not close "
                          "the wait")
        casos += 1
        if r_gem.get("GEMELO-NO") != 1:
            fallos.append("puentes: a reply on the twin bridge OLDER than the "
                          "message silenced a real wait")
        # Silent on one bridge, empty on the other: the dashboard must get ONE
        # entry for the person, and it must carry the silence, never a green
        # reading from the empty bridge.
        con = sqlite3.connect(db)
        con.execute("INSERT INTO messages VALUES (?,?,?,?,?,?)",
                    ("g3", "GEMELO-UNO", 0,
                     (ahora - timedelta(minutes=45)).isoformat(),
                     "sigo esperando", ""))
        con.commit(); con.close()
        cfg_uno = {"puentes": {"p": {"db": str(db)}, "otro": {"db": str(db2)}},
                   "vigilancia": {"puente": "p", "umbral_minutos": 20,
                                  "chats": [{"jid": "GEMELO-UNO", "quien": "U",
                                             "cliente": "U", "canal": "whatsapp",
                                             "puentes": ["p", "otro"]}]}}
        est_uno = []
        revisa(cfg_uno, ahora, est_uno, [])
        casos += 1
        if len(est_uno) != 1 or not est_uno[0]["silencio_min"]:
            fallos.append(f"puentes: dashboard entries for one person should be "
                          f"one silent entry, got {[(e['id'], e['silencio_min']) for e in est_uno]}")
        casos += 1
        cfg_mal = {"puentes": {"p": {"db": str(db)}},
                   "vigilancia": {"puente": "p", "umbral_minutos": 20,
                                  "chats": [{"jid": "X", "quien": "X",
                                             "cliente": "X", "canal": "whatsapp",
                                             "puentes": "p"}]}}
        cob_mal = []
        revisa(cfg_mal, ahora, [], cob_mal)
        if not any("debe ser una lista" in h["texto"] for h in cob_mal):
            fallos.append("puentes: a string value was not reported as a "
                          "config error")
        casos += 1
        if any(q.startswith("chat sin etiqueta (GEMELO") for q in r_gem):
            fallos.append("puentes: `todos` rediscovered a listed twin chat as "
                          "unlabeled")

        # Y el fallo del puente NO se disfraza de salud: si la base no existe,
        # el chat sale como hueco de cobertura, nunca como vigilado sano.
        casos += 1
        cfg_roto = {"puentes": {"p": {"db": str(db)}},
                    "vigilancia": {"puente": "p", "umbral_minutos": 20,
                                   "chats": [{"jid": "A", "quien": "A-ciego",
                                              "cliente": "A", "canal": "whatsapp",
                                              "puente": "no-declarado"}]}}
        est_roto, cob_roto = [], []
        revisa(cfg_roto, ahora, est_roto, cob_roto)
        if not cob_roto or any(e.get("jid") == "A" for e in est_roto):
            fallos.append("puente por chat: un puente inexistente se reporto "
                          "como chat sano en vez de hueco de cobertura")

        # ---- el reloj arranca en el PRIMERO sin contestar -------------------
        # No basta con que G avise: tiene que avisar con la espera REAL. Si
        # midiera desde el ultimo entrante daria 14 min, por debajo del umbral,
        # y G ni siquiera estaria en la lista.
        casos += 1
        g = next((s for s in silencios_wa if s["quien"] == "G"), None)
        if not g:
            fallos.append("G no aviso: se esta midiendo desde el ultimo entrante "
                          "y por eso insistir apaga la alarma")
        elif g["minutos"] < 23:
            fallos.append(f"G aviso con {g['minutos']} min: el reloj arranco en "
                          "un mensaje posterior, no en el primero sin contestar")
        casos += 1
        # y el aviso tiene que decir que la persona insistio: son 4 mensajes
        if g and "+3 mensaje" not in g["texto"]:
            fallos.append(f"el aviso no dice cuantas veces insistio: {g['texto']!r}")

        # ---- el bloque: los SANOS tambien viajan --------------------------
        # Este es el bug que el bloque vino a cerrar. Con solo los que fallan,
        # el tablero no puede distinguir "ya contestaron" de "el vigia murio".
        casos += 1
        if len(est_wa) != 8:
            fallos.append(f"el bloque deberia traer los 8 chats, trajo "
                          f"{len(est_wa)}: {[e['id'] for e in est_wa]}")
        por_cliente = {e["cliente"]: e for e in est_wa}
        casos += 1
        sanos = [c for c in "BCDH" if por_cliente.get(c, {}).get("silencio_min")
                 is not None]
        if sanos:
            fallos.append(f"chats sanos con silencio en el bloque: {sanos}")
        casos += 1
        mudos = [c for c in "AEFG"
                 if por_cliente.get(c, {}).get("silencio_min") is None
                 or not por_cliente.get(c, {}).get("desde")]
        if mudos:
            fallos.append(f"chats con silencio que salieron sanos: {mudos}")
        casos += 1
        # el bloque es lo que ve el tablero: si ahi G sale en null, el vigia
        # esta pintando verde sobre una persona que lleva 23 minutos esperando
        g_bloque = (por_cliente.get("G") or {}).get("silencio_min")
        if g and g_bloque != g["minutos"]:
            fallos.append(f"el bloque dice {g_bloque} y el aviso {g['minutos']} "
                          "para el mismo chat")
        casos += 1
        if len({e["id"] for e in est_wa}) != 8:
            fallos.append("dos vigilados comparten id y uno pisa al otro")
        # el mismo chat, otra corrida, el MISMO id: el receptor junta lecturas
        # por id y un id que cambia inventa un cliente nuevo cada vuelta
        casos += 1
        otra = []
        revisa(cfg, ahora + timedelta(minutes=7), otra, [])
        if [e["id"] for e in otra] != [e["id"] for e in est_wa]:
            fallos.append("el id de un vigilado cambio entre corridas")
        casos += 1
        if cob_wa:
            fallos.append(f"con la base sana no deberia haber huecos: {cob_wa}")

        # una base que no existe NO puede matar la revision entera: se declara
        # ciego el sensor y el otro sigue. Antes era SystemExit y no salia nada.
        casos += 1
        cfg_sin_db = {"puentes": {"p": {"db": str(db) + ".no-existe"}},
                      "vigilancia": {"puente": "p", "chats": [
                          {"jid": "A", "quien": "A", "cliente": "A"}]}}
        cob_sin, est_sin = [], []
        try:
            r_sin = revisa(cfg_sin_db, ahora, est_sin, cob_sin)
        except SystemExit as e:
            r_sin, cob_sin = ["revento"], []
            fallos.append(f"una base ausente tumbo la revision entera: {e}")
        if r_sin != [] or not any(c["sensor"] == "whatsapp" and c["falla"]
                                  for c in cob_sin):
            fallos.append(f"una base ausente deberia salir en cobertura: {cob_sin}")
        casos += 1
        if est_sin:
            fallos.append("lo que no se pudo mirar no puede salir como sano "
                          f"en el bloque: {est_sin}")

        # la fraccion de 9 digitos del puente real no debe romper el parseo
        casos += 1
        try:
            t = parse_ts("2026-08-03 04:32:36.862676867-06:00")
            if t.utcoffset() != timedelta(hours=-6):
                fallos.append("parse_ts perdio la zona horaria")
        except Exception as e:
            fallos.append(f"parse_ts murio con la fraccion larga: {e}")

    # ---- sensor de correo. Sin red: se inyecta el buscador. -----------------
    # Los tiempos son RELATIVOS a `ahora` a proposito. Con marcas fijas en el
    # futuro, un error de signo en la comparacion pasa igual y el selftest
    # aprueba un detector muerto, que ya paso una vez con este mismo patron.
    def falso_buscador(direccion, dias):
        def ms(hace_min):
            return int((ahora - timedelta(minutes=hace_min)).timestamp() * 1000)
        return [
            # G: el cliente escribio hace 5 h y nadie contesto   -> DEBE avisar
            {"hilo": "G", "id": "g1", "mio": False, "de": direccion,
             "ts": ms(300), "extracto": "quedo pendiente tu confirmacion"},
            # H: el cliente escribio, pero lo ULTIMO del hilo es mio -> NO avisa
            {"hilo": "H", "id": "h1", "mio": True, "de": "yo",
             "ts": ms(300), "extracto": "ya te respondi"},
            # I: entrante reciente, aun no vence el umbral       -> NO avisa
            {"hilo": "I", "id": "i1", "mio": False, "de": direccion,
             "ts": ms(10), "extracto": "una duda rapida"},
            # J: autorespondedor viejo, nadie espera nada        -> NO avisa
            {"hilo": "J", "id": "j1", "mio": False, "auto": True,
             "de": direccion, "ts": ms(600),
             "extracto": "Estare fuera de la oficina regresando el lunes"},
        ]

    cfg_correo = {"vigilancia": {"correo": {
        "umbral_minutos": 240, "dias": 3,
        "remitentes": [{"de": "cliente.example", "quien": "Cliente",
                        "cliente": "Cliente", "canal": "correo"}]}}}
    vistos = {s["id"] for s in revisa_correo(cfg_correo, ahora, falso_buscador)}
    casos += 3
    casos += 1
    for mid, debia in (("g1", True), ("h1", False), ("i1", False), ("j1", False)):
        if (mid in vistos) != debia:
            fallos.append(
                f"correo {mid}: {'debia avisar y callo' if debia else 'no debia avisar y grito'}")

    # el remitente tambien entra al bloque, con el silencio mas viejo de sus
    # hilos: el tablero es por cliente, no por hilo
    casos += 1
    est_mail = []
    revisa_correo(cfg_correo, ahora, falso_buscador, estados=est_mail)
    if len(est_mail) != 1 or est_mail[0]["canal"] != "correo":
        fallos.append(f"el remitente no entro al bloque: {est_mail}")
    casos += 1
    if est_mail and est_mail[0]["silencio_min"] != 300:
        fallos.append(f"el bloque no tomo el silencio del hilo callado: {est_mail}")

    # el mismo bug del reloj, en correo: un hilo donde el cliente mando tres
    # correos seguidos. El ULTIMO lleva 100 min (bajo el umbral de 240) y el
    # PRIMERO sin contestar lleva 400 (encima). `hilos_gmail` tiene que traer el
    # ts del primero, asi que aqui se comprueba que revisa_correo lo respeta.
    casos += 1
    def buscador_insiste(direccion, dias):
        return [{"hilo": "K", "id": "k3", "mio": False, "cuantos": 3,
                 "ts": int((ahora - timedelta(minutes=400)).timestamp() * 1000),
                 "extracto": "te mande el archivo, me confirmas?"}]
    sil_k = revisa_correo(cfg_correo, ahora, buscador_insiste)
    if not sil_k or sil_k[0]["minutos"] < 400:
        fallos.append(f"el hilo insistente no aviso con la espera real: {sil_k}")
    casos += 1
    if sil_k and "+2 correo" not in sil_k[0]["texto"]:
        fallos.append(f"el aviso no dice que insistio por correo: {sil_k[0]['texto']!r}")

    # el recorrido del hilo, sin red: de donde arranca la espera
    hilo_insiste = [{"id": "m1", "internalDate": "100", "labelIds": ["SENT"]},
                    {"id": "m2", "internalDate": "200", "labelIds": ["INBOX"]},
                    {"id": "m3", "internalDate": "300", "labelIds": ["INBOX"]},
                    {"id": "m4", "internalDate": "400", "labelIds": ["INBOX"]}]
    casos += 1
    arranca, cuantos = arranca_hilo(hilo_insiste)
    if arranca["id"] != "m2" or cuantos != 3:
        fallos.append(f"el hilo arranco en el mensaje equivocado: {arranca['id']}, "
                      f"{cuantos} pendientes")
    casos += 1
    # si lo ultimo del hilo es mio, no hay espera abierta
    arranca, cuantos = arranca_hilo(hilo_insiste + [
        {"id": "m5", "internalDate": "500", "labelIds": ["SENT"]}])
    if cuantos != 0:
        fallos.append("un hilo ya contestado no puede traer pendientes")
    casos += 1
    # un hilo sin ninguna respuesta mia arranca en el primer mensaje de todos
    arranca, cuantos = arranca_hilo([m for m in hilo_insiste if "INBOX" in m["labelIds"]])
    if arranca["id"] != "m2" or cuantos != 3:
        fallos.append("un hilo sin respuesta mia deberia arrancar en el primero")
    casos += 1
    # a thread whose mails all went to Trash is handled: nothing left to wait on
    if sin_descartados([{"id": "t1", "labelIds": ["UNREAD", "TRASH"]},
                        {"id": "t2", "labelIds": ["SPAM"]}]):
        fallos.append("a trashed or spam mail still counts as waiting")
    casos += 1
    # trash in the middle of a live thread is dropped, the inbox mails stay
    vivos = sin_descartados(hilo_insiste + [{"id": "t3", "labelIds": ["TRASH"]}])
    if [m["id"] for m in vivos] != ["m1", "m2", "m3", "m4"]:
        fallos.append("dropping trash also dropped live mails")
    casos += 1
    # my reply was trashed afterwards: the thread is still answered
    arranca, cuantos = arranca_hilo(sin_descartados(hilo_insiste + [
        {"id": "m5", "internalDate": "500", "labelIds": ["SENT", "TRASH"]}]))
    if cuantos != 0:
        fallos.append("a trashed reply of mine reopened the thread")
    casos += 1
    # the client's last mail is trashed: the wait still starts at the first live one
    arranca, cuantos = arranca_hilo(sin_descartados(hilo_insiste + [
        {"id": "t4", "internalDate": "500", "labelIds": ["INBOX", "TRASH"]}]))
    if arranca["id"] != "m2" or cuantos != 3:
        fallos.append("a trashed client mail changed where the wait starts")
    casos += 1
    # a thread that is only a calendar invitation is not waiting on a reply
    if sin_descartados([{"id": "i1", "labelIds": ["INBOX", "UNREAD"]}], {"i1"}):
        fallos.append("a calendar invitation still counts as waiting")
    casos += 1
    # an invitation after a real question does not hide the question
    arranca, cuantos = arranca_hilo(sin_descartados(hilo_insiste + [
        {"id": "i2", "internalDate": "500", "labelIds": ["INBOX"]}], {"i2"}))
    if arranca["id"] != "m2" or cuantos != 3:
        fallos.append("an invitation changed where the wait starts")
    casos += 1
    # a reply of mine is kept even if its id were among the invitations
    if not sin_descartados([{"id": "s1", "labelIds": ["SENT"]}], {"s1"}):
        fallos.append("a reply of mine was dropped as an invitation")
    casos += 1
    # an Exchange meeting request is an invitation
    if not es_invitacion({"payload": {"headers": [
            {"name": "X-MS-Exchange-Calendar-Series-Instance-Id", "value": "BAAA"}]}}):
        fallos.append("an Exchange meeting request was not seen as an invitation")
    casos += 1
    # a Google Calendar invite is an invitation
    if not es_invitacion({"payload": {"headers": [
            {"name": "Subject", "value": "Invitation: UAT @ Tue 13 Oct"}]}}):
        fallos.append("a Google Calendar invite was not seen as an invitation")
    casos += 1
    # a real question with an .ics attached is NOT an invitation
    if es_invitacion({"payload": {"headers": [
            {"name": "Subject", "value": "RE: can you make this slot?"}]}}):
        fallos.append("a question with an .ics was silenced as an invitation")

    # un remitente sin ningun hilo callado va SANO, en null. Sin esto no hay
    # verdes de correo.
    casos += 1
    est_mail = []
    revisa_correo(cfg_correo, ahora,
                  lambda d, dias: [{"hilo": "H", "id": "h1", "mio": True,
                                    "ts": 0, "extracto": ""}],
                  estados=est_mail)
    if len(est_mail) != 1 or est_mail[0]["silencio_min"] is not None:
        fallos.append(f"un remitente sin silencio deberia ir en null: {est_mail}")

    # sin seccion de correo en la config, el sensor calla en vez de reventar
    casos += 1
    if revisa_correo({"vigilancia": {}}, ahora, falso_buscador) != []:
        fallos.append("sin config de correo el sensor deberia devolver vacio")

    # un fallo de red NO puede tumbar la revision: se avisa y se sigue
    casos += 1
    def buscador_roto(direccion, dias):
        raise urllib.error.URLError("red caida de prueba")
    est_roto = []
    try:
        if revisa_correo(cfg_correo, ahora, buscador_roto, estados=est_roto) != []:
            fallos.append("con la red caida el sensor no deberia inventar silencios")
    except Exception as e:
        fallos.append(f"un fallo de red tumbo la revision entera: {e}")
    # ...y sobre todo NO puede declararlo sano: un null que nadie midio es un
    # verde inventado, que es peor que un hueco declarado.
    casos += 1
    if est_roto:
        fallos.append(f"un remitente que no se pudo mirar salio como sano: {est_roto}")

    # ---- cobertura. Un hueco que no se cuenta es un falso verde. ------------
    casos += 1
    cob = []
    revisa_correo({"vigilancia": {}}, ahora, falso_buscador, cob)
    if not any("no configurado" in c["texto"] for c in cob):
        fallos.append("sin seccion de correo, la cobertura deberia decirlo")

    # ...pero "esta casa no vigila correo" es configuracion, no averia: no
    # puede sacar un aviso de degradacion cada dia por si sola.
    casos += 1
    if any(c["falla"] for c in cob):
        fallos.append("'no configurado' no es una falla y se marco como tal")

    casos += 1
    cob = []
    revisa_correo(cfg_correo, ahora, buscador_roto, cob)
    if not any("no pude revisar" in c["texto"] for c in cob):
        fallos.append("con la red caida, la cobertura deberia decirlo")
    casos += 1
    if not all(c["falla"] for c in cob):
        fallos.append("una red caida SI es falla y no se marco")

    casos += 1
    cob = []
    revisa_correo(cfg_correo, ahora, falso_buscador, cob)
    if cob:
        fallos.append(f"sin huecos la cobertura deberia ir vacia, trajo {cob}")

    # el texto que VIAJA en el aviso, no solo la lista interna
    hueco = [{"texto": "sensor de correo: SALTADO", "falla": True}]
    casos += 1
    if "completa" not in texto_cobertura([]):
        fallos.append("sin huecos el aviso deberia decir cobertura completa")
    casos += 1
    if "REDUCIDA" not in texto_cobertura(hueco):
        fallos.append("con un hueco el aviso deberia gritar cobertura reducida")

    # el cuerpo del aviso tiene que llevar el silencio Y la cobertura
    casos += 1
    uno = [{"quien": "chat X", "minutos": 44,
            "desde": "2026-01-01T00:00:00+00:00", "texto": "me sigue fallando"}]
    cuerpo = cuerpo_aviso(uno, hueco, "maquina")
    if not ("chat X" in cuerpo and "44" in cuerpo and "REDUCIDA" in cuerpo):
        fallos.append(f"el cuerpo del aviso se comio algo: {cuerpo!r}")

    # ---- el bloque estructurado: contrato con el receptor -------------------
    def lee_bloque(texto):
        """Lo mismo que hace el receptor: buscar la marca y parsear lo que sigue."""
        i = texto.rfind(MARCA_BLOQUE)
        if i < 0:
            return None
        return json.loads(texto[i + len(MARCA_BLOQUE):])

    est_demo = [
        estado_vigilado("Dragon", "whatsapp", "1@g.us", "grupo de proyecto",
                        5371, "2026-08-07T18:07:00+00:00"),
        estado_vigilado("Despacho", "whatsapp", "2@lid", "privado"),
    ]
    casos += 1
    d = lee_bloque(cuerpo_aviso(uno, hueco, "maquina", est_demo, ahora))
    if not d or len(d.get("chats") or []) != 2:
        fallos.append(f"el aviso con silencios no llevo el bloque: {d}")
    # y tambien el aviso DEGRADADO, que es cuando mas falta hace saber que se vio
    casos += 1
    d = lee_bloque(cuerpo_aviso([], hueco, "maquina", est_demo, ahora))
    if not d or len(d.get("chats") or []) != 2:
        fallos.append(f"el aviso degradado no llevo el bloque: {d}")
    casos += 1
    if d.get("cobertura", {}).get("correo") is not False:
        fallos.append(f"con el sensor de correo caido, cobertura.correo deberia "
                      f"ser false: {d.get('cobertura')}")
    casos += 1
    if d.get("cobertura", {}).get("whatsapp") is not True:
        fallos.append("un hueco de correo no puede apagar el sensor de WhatsApp")
    casos += 1
    if "SALTADO" not in (d.get("cobertura", {}).get("nota") or ""):
        fallos.append(f"la nota de cobertura no dice el motivo: {d.get('cobertura')}")
    # el pulso sin nada roto: cobertura completa y ningun silencio
    casos += 1
    d = lee_bloque(cuerpo_aviso([], [], "maquina", est_demo, ahora))
    cb = (d or {}).get("cobertura") or {}
    if not (cb.get("whatsapp") and cb.get("correo") and cb.get("nota") == ""):
        fallos.append(f"sin huecos la cobertura del bloque deberia ir limpia: {cb}")
    casos += 1
    if d.get("emisor") != "maquina" or not d.get("ts"):
        fallos.append(f"el bloque no dice quien ni cuando: {d}")
    # nada puede ir DESPUES del JSON: el receptor parsea hasta el final
    casos += 1
    texto = cuerpo_aviso([], [], "maquina", est_demo, ahora)
    if not texto.rstrip().endswith("}"):
        fallos.append("el bloque no quedo al final del cuerpo")
    # un sano viaja con los dos campos en null, no ausentes
    casos += 1
    sano = [c for c in d["chats"] if c["cliente"] == "Despacho"][0]
    if sano["silencio_min"] is not None or sano["desde"] is not None:
        fallos.append(f"un chat sano deberia ir en null: {sano}")
    casos += 1
    if sano["prueba"] is not False:
        fallos.append("en operacion normal, prueba deberia ser false")

    # la marca de prueba: por entorno y por entrada de config
    previo_p = os.environ.get("WA_VIGIA_PRUEBA")
    try:
        casos += 1
        os.environ["WA_VIGIA_PRUEBA"] = "1"
        if estado_vigilado("X", "whatsapp", "j", "e")["prueba"] is not True:
            fallos.append("WA_VIGIA_PRUEBA=1 deberia marcar la corrida")
        casos += 1
        os.environ["WA_VIGIA_PRUEBA"] = "0"
        if estado_vigilado("X", "whatsapp", "j", "e", prueba=True)["prueba"] is not True:
            fallos.append("una entrada de fixture deberia marcarse aunque el "
                          "entorno diga que no")
    finally:
        os.environ.pop("WA_VIGIA_PRUEBA", None)
        if previo_p is not None:
            os.environ["WA_VIGIA_PRUEBA"] = previo_p

    # el id no publica el JID ni el dominio, que son dato de cliente
    casos += 1
    ident = slug_vigilado("Dragon", "whatsapp", "120363413996637804@g.us")
    if "120363413996637804" in ident or "@" in ident:
        fallos.append(f"el id del bloque esta publicando el JID: {ident}")
    casos += 1
    if slug_vigilado("Dragon", "whatsapp", "a@x") == slug_vigilado("Dragon", "correo", "a@x"):
        fallos.append("dos canales del mismo cliente comparten id")

    # ---- el asunto AGRUPA, no repite la etiqueta por hallazgo ---------------
    # Antes salia "sin respuesta en Dragon (correo), Dragon (correo), Dragon
    # (correo), Dragon (correo)": cuatro correos del mismo remitente, cuatro
    # repeticiones y un asunto que no decia nada.
    cuatro = [{"quien": "Dragon (correo)", "cliente": "Dragon",
               "canal": "correo", "minutos": 300 + i, "desde": "x",
               "texto": "t"} for i in range(4)]
    casos += 1
    a_cuatro = asunto_aviso(cuatro, [])
    if a_cuatro != "Octorato: sin respuesta en Dragon (4 correos)":
        fallos.append(f"el asunto no agrupo los hallazgos: {a_cuatro!r}")
    casos += 1
    if a_cuatro.count("Dragon") != 1:
        fallos.append(f"el asunto repite el cliente: {a_cuatro!r}")
    casos += 1
    mixto = cuatro + [{"quien": "grupo del despacho", "cliente": "Despacho",
                       "canal": "whatsapp", "minutos": 44, "desde": "x",
                       "texto": "t"}]
    a_mixto = asunto_aviso(mixto, [])
    if a_mixto != "Octorato: sin respuesta en Dragon (4 correos), Despacho (1 chat)":
        fallos.append(f"el asunto agrupado salio mal: {a_mixto!r}")
    casos += 1
    # un cliente con los dos canales sale una sola vez, con los dos conteos
    dos = cuatro[:2] + [{"quien": "Dragon", "cliente": "Dragon",
                         "canal": "whatsapp", "minutos": 44, "desde": "x",
                         "texto": "t"}]
    a_dos = asunto_aviso(dos, [])
    if a_dos != "Octorato: sin respuesta en Dragon (2 correos, 1 chat)":
        fallos.append(f"un cliente con dos canales salio mal: {a_dos!r}")
    casos += 1
    # y el asunto cabe en SNS, que corta en 99
    if len(asunto_aviso(mixto, [])) > 99:
        fallos.append("el asunto agrupado no cabe en el limite de SNS")
    # el pulso no puede contradecir a su propio bloque: si un silencio ya
    # avisado sigue abierto, el asunto NO puede decir "ningun silencio"
    casos += 1
    a_pulso = asunto_aviso([], [], est_demo)
    if "ningun silencio" in a_pulso or "Dragon" not in a_pulso:
        fallos.append(f"el pulso se contradice con su bloque: {a_pulso!r}")
    casos += 1
    sanos_solo = [e for e in est_demo if e["silencio_min"] is None]
    a_limpio = asunto_aviso([], [], sanos_solo)
    if "ningun silencio abierto" not in a_limpio:
        fallos.append(f"con todo sano el pulso deberia decirlo: {a_limpio!r}")
    casos += 1
    if len(a_pulso) > 99 or len(a_limpio) > 99:
        fallos.append("el asunto del pulso no cabe en el limite de SNS")
    casos += 1
    c_pulso = cuerpo_aviso([], [], "maquina", est_demo, ahora)
    if "NUEVOS" not in c_pulso:
        fallos.append(f"el cuerpo del pulso no distingue nuevo de abierto: {c_pulso!r}")

    # ---- degradacion: un sensor caido AVISA aunque no haya ni un silencio ---
    # Este es el modo que dejaba el punto ciego: sin silencios el vigia salia
    # con 0 y la unica huella quedaba en el journal.
    casos += 1
    if id_degradacion([]) is not None:
        fallos.append("sin fallas no deberia haber aviso de degradacion")
    casos += 1
    if id_degradacion([{"texto": "no configurado", "falla": False}]) is not None:
        fallos.append("un hueco que no es falla no deberia sacar aviso")
    casos += 1
    if id_degradacion(hueco, ahora) is None:
        fallos.append("una falla deberia sacar su propio aviso")

    # el mismo fallo dos veces = el MISMO id, o el vigia grita cada 5 min
    casos += 1
    if id_degradacion(hueco, ahora) != id_degradacion(list(hueco), ahora):
        fallos.append("el id de degradacion no es estable entre corridas")
    # y los digitos que cambian entre corridas no pueden mover el id
    casos += 1
    a = id_degradacion([{"texto": "no pude revisar x (id 123)", "falla": True}], ahora)
    b = id_degradacion([{"texto": "no pude revisar x (id 987)", "falla": True}], ahora)
    if a != b:
        fallos.append("un numero que cambia convierte el aviso en ruido cada vuelta")
    # un fallo DISTINTO si es un aviso distinto
    casos += 1
    otro = [{"texto": "Google rechazo el refresh_token", "falla": True}]
    if id_degradacion(hueco, ahora) == id_degradacion(otro, ahora):
        fallos.append("dos fallas distintas comparten id y una se pierde")
    # manana vuelve a gritar: un sensor roto no puede avisarse una sola vez
    casos += 1
    if id_degradacion(hueco, ahora) == id_degradacion(hueco, ahora + timedelta(days=1)):
        fallos.append("un sensor roto deberia volver a avisar al dia siguiente")

    # el aviso SIN silencios tiene que decir que esta degradado, no verse limpio
    casos += 1
    cuerpo = cuerpo_aviso([], hueco, "maquina")
    if "NO pudo mirar todo" not in cuerpo or "REDUCIDA" not in cuerpo:
        fallos.append(f"el aviso de degradacion se ve limpio: {cuerpo!r}")
    casos += 1
    if "DEGRADADO" not in asunto_aviso([], hueco):
        fallos.append("el asunto no dice que el vigia esta degradado")
    casos += 1
    if "chat X" not in asunto_aviso(uno, []):
        fallos.append("con silencios el asunto deberia nombrarlos")

    # ---- canal. Un typo NO puede caer en silencio al default. --------------
    previo = os.environ.get("WA_VIGIA_CANAL")
    try:
        for valor, debia_reventar in ((None, False), ("gmail", False),
                                      ("canario", False), ("CANARIO", False),
                                      ("whatsapp", False),
                                      ("canaro", True), ("", True)):
            casos += 1
            if valor is None:
                os.environ.pop("WA_VIGIA_CANAL", None)
            else:
                os.environ["WA_VIGIA_CANAL"] = valor
            try:
                canal_activo()
                reventado = False
            except SystemExit:
                reventado = True
            if reventado != debia_reventar:
                fallos.append(
                    f"canal {valor!r}: {'debia reventar y paso' if debia_reventar else 'no debia reventar y reventado'}")
    finally:
        os.environ.pop("WA_VIGIA_CANAL", None)
        if previo is not None:
            os.environ["WA_VIGIA_CANAL"] = previo

    # ---- publicacion. Sin red: se inyecta el corredor del subproceso. -------
    class Resp:
        def __init__(self, rc, out="", err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    visto_cmd = {}

    def corredor_ok(cmd):
        visto_cmd["cmd"] = cmd
        return Resp(0, "abc-123\n")

    casos += 1
    cfg_c = {"vigilancia": {"canario": {
        "tema": "arn:aws:sns:mx-central-1:000000000000:tema-de-prueba"}}}
    mid = avisa_canario(cfg_c, [{"quien": "chat X", "minutos": 44,
                                 "desde": "2026-01-01T00:00:00+00:00",
                                 "texto": "hola"}], [], "maquina", corredor_ok)
    if mid != "abc-123":
        fallos.append(f"la publicacion no devolvio el MessageId: {mid!r}")

    # la region tiene que salir del ARN, no de una constante
    casos += 1
    cmd = visto_cmd.get("cmd") or []
    if "--region" not in cmd or cmd[cmd.index("--region") + 1] != "mx-central-1":
        fallos.append(f"la region no salio del ARN: {cmd}")

    # un ARN roto se rechaza antes de gastar una llamada
    casos += 1
    try:
        publica_sns("esto-no-es-un-arn", "a", "b", corredor_ok)
        fallos.append("un ARN roto deberia reventar y paso")
    except RuntimeError:
        pass

    # si aws falla, la publicacion NO puede verse exitosa
    casos += 1
    try:
        publica_sns("arn:aws:sns:mx-central-1:000000000000:t", "a", "b",
                    lambda c: Resp(255, "", "AccessDenied"))
        fallos.append("un aws que falla deberia reventar y paso")
    except RuntimeError:
        pass

    # sin tema en la config, el canal canario no puede fingir que aviso
    casos += 1
    try:
        avisa_canario({"vigilancia": {}}, [], [], "maquina", corredor_ok)
        fallos.append("sin tema de SNS deberia reventar y paso")
    except RuntimeError:
        pass

    # ---- whatsapp. Sin red: se inyecta el poster. El numero sale de la config
    # o del entorno, NUNCA del script. Sin destino, revienta.
    prev_wa_dest = os.environ.pop("WA_VIGIA_WA_DEST", None)
    try:
        visto_wa = {}

        def poster_ok(endpoint, cuerpo):
            visto_wa["endpoint"] = endpoint
            visto_wa["cuerpo"] = json.loads(cuerpo.decode())
            return '{"success":true,"message_id":"WA1"}'

        casos += 1
        cfg_wa = {"vigilancia": {"whatsapp": {"destino": "5210000000000"}}}
        avisa_whatsapp(cfg_wa, [{"quien": "chat X", "minutos": 44,
                                 "desde": "2026-01-01T00:00:00+00:00",
                                 "texto": "hola"}], [], poster=poster_ok)
        if visto_wa.get("cuerpo", {}).get("recipient") != "5210000000000":
            fallos.append(f"el aviso WA no fue al destino de la config: {visto_wa}")

        casos += 1
        if "chat X" not in (visto_wa.get("cuerpo", {}).get("message") or ""):
            fallos.append(f"el aviso WA no nombra el silencio: {visto_wa}")

        # sin destino (ni env ni config), el canal whatsapp NO puede fingir que
        # aviso: revienta, no le pega a un numero cualquiera.
        casos += 1
        try:
            avisa_whatsapp({"vigilancia": {}}, [], [], poster=poster_ok)
            fallos.append("sin destino WA deberia reventar y paso")
        except SystemExit:
            pass
    finally:
        if prev_wa_dest is not None:
            os.environ["WA_VIGIA_WA_DEST"] = prev_wa_dest

    # ---- fuente de la credencial. Sin red: se inyectan corredor y lector. ---
    # La laptop lee archivos y la instancia lee Secrets Manager, con el MISMO
    # archivo. Lo que se prueba aqui es que elegir mal no pase en silencio y
    # que el secreto no acabe nunca en disco ni en la linea de comando.
    previo_f = os.environ.get("WA_VIGIA_GMAIL")
    try:
        for valor, debia_reventar in ((None, False), ("archivos", False),
                                      ("secretsmanager", False),
                                      ("SecretsManager", False),
                                      ("secretmanager", True), ("", True)):
            casos += 1
            if valor is None:
                os.environ.pop("WA_VIGIA_GMAIL", None)
            else:
                os.environ["WA_VIGIA_GMAIL"] = valor
            try:
                fuente_gmail()
                reventado = False
            except SystemExit:
                reventado = True
            if reventado != debia_reventar:
                fallos.append(
                    f"fuente {valor!r}: {'debia reventar y paso' if debia_reventar else 'no debia reventar y reventado'}")
    finally:
        os.environ.pop("WA_VIGIA_GMAIL", None)
        if previo_f is not None:
            os.environ["WA_VIGIA_GMAIL"] = previo_f

    visto_sec = {}

    def corredor_secreto(cmd):
        visto_sec["cmd"] = cmd
        return Resp(0, '{"refresh_token": "no-real"}')

    casos += 1
    if secreto_aws("un/secreto", "mx-central-1", corredor_secreto).get(
            "refresh_token") != "no-real":
        fallos.append("secreto_aws no devolvio el JSON del secreto")
    casos += 1
    cmd = visto_sec.get("cmd") or []
    if "--region" not in cmd or cmd[cmd.index("--region") + 1] != "mx-central-1":
        fallos.append(f"secreto_aws no respeto la region pedida: {cmd}")
    casos += 1
    if "--secret-id" not in cmd or cmd[cmd.index("--secret-id") + 1] != "un/secreto":
        fallos.append(f"secreto_aws pidio otro secreto: {cmd}")

    # un secreto que no existe NO puede verse como una credencial vacia
    casos += 1
    try:
        secreto_aws("no/existe", "mx-central-1",
                    lambda c: Resp(254, "", "ResourceNotFoundException: "
                                           "Secrets Manager can't find the specified secret."))
        fallos.append("un secreto inexistente deberia reventar y paso")
    except RuntimeError as e:
        if "ResourceNotFound" not in str(e):
            fallos.append(f"el error de AWS se perdio por el camino: {e}")

    # con secretos en la config, el disco NO se toca
    casos += 1
    pedidos = []

    def lector_falso(nombre, region):
        pedidos.append(nombre)
        return ({"refresh_token": "r"} if nombre.endswith("credentials")
                else {"installed": {"client_id": "i", "client_secret": "s"}})

    secretos = {"region": "mx-central-1", "credenciales": "octo/credentials",
                "claves": "octo/keys"}
    cred, keys = credenciales_gmail(secretos, lector_falso)
    if pedidos != ["octo/credentials", "octo/keys"] or "refresh_token" not in cred:
        fallos.append(f"credenciales_gmail no leyo de Secrets Manager: {pedidos}")

    # WA_VIGIA_GMAIL=secretsmanager sin bloque en la config: SALTA y lo grita.
    # Callar aqui seria el mismo punto ciego con otro disfraz.
    casos += 1
    cob = []
    r = revisa_correo(cfg_correo, ahora, None, cob, "secretsmanager")
    if r != [] or not any("secretos" in c["texto"] and c["falla"] for c in cob):
        fallos.append(f"sin bloque de secretos deberia saltar y avisarlo: {cob}")

    # A Google 5xx on the token endpoint is retried; a 4xx is not.
    def urlopen_secuencia(codigos):
        llamadas = []

        def falso(url, data=None, timeout=None):
            llamadas.append(url)
            c = codigos[min(len(llamadas), len(codigos)) - 1]
            if c == 200:
                return io.BytesIO(b'{"access_token":"at-prueba"}')
            raise urllib.error.HTTPError(url, c, "x", {},
                                         io.BytesIO(b'{"error":"internal_failure"}'))
        return falso, llamadas

    real_urlopen_r = urllib.request.urlopen
    pausas = []
    try:
        casos += 1
        urllib.request.urlopen, llamadas = urlopen_secuencia([503, 200])
        try:
            at = token_gmail(secretos, lector_falso, dormir=pausas.append)
            if at != "at-prueba" or len(llamadas) != 2 or pausas != [PAUSAS_TOKEN_S[0]]:
                fallos.append(f"un 503 pasajero no se reintento: {len(llamadas)} {pausas}")
        except RuntimeError as e:
            fallos.append(f"un 503 pasajero tumbo el token: {e}")

        casos += 1
        pausas.clear()
        urllib.request.urlopen, llamadas = urlopen_secuencia([500, 500, 500, 500])
        try:
            token_gmail(secretos, lector_falso, dormir=pausas.append)
            fallos.append("un 500 persistente deberia reventar y paso")
        except RuntimeError as e:
            if len(llamadas) != len(PAUSAS_TOKEN_S) + 1 or "tras" not in str(e) \
                    or "internal_failure" not in str(e) or pausas != list(PAUSAS_TOKEN_S):
                fallos.append(f"un 500 persistente: {len(llamadas)} llamadas, {e}")

        casos += 1
        pausas.clear()
        urllib.request.urlopen, llamadas = urlopen_secuencia([400, 200])
        try:
            token_gmail(secretos, lector_falso, dormir=pausas.append)
            fallos.append("un 400 no deberia reintentarse ni pasar")
        except RuntimeError:
            if len(llamadas) != 1 or pausas:
                fallos.append(f"un 400 se reintento: {len(llamadas)} {pausas}")
    finally:
        urllib.request.urlopen = real_urlopen_r

    # Google rechaza el refresh_token: el motivo tiene que llegar al aviso.
    casos += 1

    def urlopen_rechaza(url, data=None, timeout=None):
        raise urllib.error.HTTPError(
            "https://oauth2.googleapis.com/token", 400, "Bad Request", {},
            io.BytesIO(b'{"error":"invalid_grant","error_description":'
                       b'"Token has been expired or revoked."}'))

    real_urlopen = urllib.request.urlopen
    urllib.request.urlopen = urlopen_rechaza
    try:
        try:
            token_gmail(secretos, lector_falso)
            fallos.append("un refresh_token rechazado deberia reventar y paso")
        except RuntimeError as e:
            if "invalid_grant" not in str(e):
                fallos.append(f"el rechazo de Google no dijo por que: {e}")
        # y ese rechazo tiene que salir como COBERTURA, no tumbar la revision.
        # Se cambia el lector global para no salir a AWS de verdad: un
        # selftest que llama a la nube deja de ser una prueba y pasa a ser una
        # corrida que depende de credenciales.
        real_secreto = secreto_aws
        cfg_sec = {"vigilancia": {"correo": {
            "umbral_minutos": 240, "dias": 3, "secretos": secretos,
            "remitentes": [{"de": "cliente.example", "quien": "Cliente"}]}}}
        try:
            secreto_aws = lector_falso
            casos += 1
            cob = []
            try:
                r = revisa_correo(cfg_sec, ahora, None, cob, "secretsmanager")
            except Exception as e:
                r, cob = ["revento"], []
                fallos.append(f"un rechazo de Google tumbo la revision: {e}")
            if r != [] or not any("invalid_grant" in c["texto"] and c["falla"]
                                  for c in cob):
                fallos.append(f"el rechazo de Google no viajo en la cobertura: {cob}")

            # el ROJO de verdad: el secreto no existe. Tiene que salir en la
            # cobertura como falla, no como "no hay correo pendiente".
            casos += 1
            def secreto_ausente(nombre, region):
                raise RuntimeError("ResourceNotFoundException: Secrets Manager "
                                   "can't find the specified secret.")
            secreto_aws = secreto_ausente
            cob = []
            r = revisa_correo(cfg_sec, ahora, None, cob, "secretsmanager")
            if r != [] or not any("ResourceNotFound" in c["texto"] and c["falla"]
                                  for c in cob):
                fallos.append(f"un secreto inexistente no viajo en la cobertura: {cob}")
            casos += 1
            if id_degradacion(cob) is None:
                fallos.append("un secreto inexistente deberia sacar aviso solo")
        finally:
            secreto_aws = real_secreto
    finally:
        urllib.request.urlopen = real_urlopen

    # ---- el ancla no arranca en un mensaje que no espera ---------------------
    # El caso real: un away message de WhatsApp Business quedo de ancla y la
    # alerta reporto la edad de ESE mensaje en vez de la de la pregunta viva.
    casos += 1
    auto = "Gracias por tu mensaje. En este momento no podemos responder, " \
           "pero lo haremos lo antes posible."
    if not no_espera(auto, None):
        fallos.append("un aviso de ausencia no deberia arrancar el reloj")
    casos += 1
    # la direccion cara del error: un cliente real NO se puede callar
    for vivo in ("igual mis compañeras les falla los comandos",
                 "gracias, pero me sigue fallando",
                 "segun entendi estamos en Pausa, me confirmas?"):
        if no_espera(vivo, None):
            fallos.append(f"se callo un mensaje vivo: {vivo!r}")
    casos += 1
    if not no_espera("gracias", None) or no_espera("hola", None):
        fallos.append("no_espera perdio el comportamiento de es_acuse")

    # ---- peldaños: un silencio viejo tiene que volver a gritar ---------------
    casos += 1
    if escalon(21) != 0 or escalon(59) != 0:
        fallos.append("recien vencido el umbral deberia ser peldaño 0")
    casos += 1
    if escalon(60) != 1 or escalon(240) != 2 or escalon(1440) != 3:
        fallos.append(f"los peldaños de 1h/4h/1d no dan 1/2/3: "
                      f"{escalon(60)}/{escalon(240)}/{escalon(1440)}")
    casos += 1
    if escalon(2880) != 4 or escalon(10076) != 8:
        fallos.append(f"pasado el primer dia deberia subir uno por dia: "
                      f"{escalon(2880)}/{escalon(10076)}")
    casos += 1
    # el bug que esto mata: misma clave para siempre = un solo grito
    if escalon(30) == escalon(10076):
        fallos.append("20 min y 7 dias no pueden compartir peldaño")

    # ---- estado: solo se marca lo que YA se aviso ---------------------------
    guardado = ESTADO
    try:
        with tempfile.TemporaryDirectory() as tmp:
            ESTADO = Path(tmp) / "estado.json"
            casos += 1
            if sin_avisar(["x1", "x2"]) != ["x1", "x2"]:
                fallos.append("con estado vacio todo deberia estar sin avisar")
            casos += 1
            marca_avisados(["x1"])
            if sin_avisar(["x1", "x2"]) != ["x2"]:
                fallos.append("marca_avisados no filtro lo ya avisado")
            casos += 1
            # el modo que costo la alerta: mirar sin marcar NO puede consumirla
            if sin_avisar(["x2"]) != ["x2"]:
                fallos.append("mirar sin marcar se comio el aviso pendiente")

            # ---- el pulso: el estado completo se republica cada tanto -------
            # Sin pulso, el tablero solo tiene dato cuando algo falla y nunca
            # puede pintar un verde fresco.
            casos += 1
            if not toca_pulso(ahora):
                fallos.append("sin pulso previo, el primero deberia salir")
            casos += 1
            marca_pulso(ahora)
            if toca_pulso(ahora):
                fallos.append("el pulso salio dos veces seguidas: seria ruido "
                              "cada 5 minutos")
            casos += 1
            if not toca_pulso(ahora + timedelta(minutes=PULSO_MIN)):
                fallos.append("pasado el intervalo, el pulso deberia volver")
            casos += 1
            # marcar el pulso NO puede borrar lo ya avisado, o el vigia repite
            # cada silencio viejo en la siguiente vuelta
            if sin_avisar(["x1", "x2"]) != ["x2"]:
                fallos.append("marcar el pulso se comio la memoria de avisados")
            casos += 1
            # el formato viejo del archivo (una lista pelada) se sigue leyendo
            ESTADO.write_text(json.dumps(["v1", "v2"]))
            if sin_avisar(["v1", "v3"]) != ["v3"]:
                fallos.append("el estado en formato viejo dejo de leerse y el "
                              "vigia va a repetir todo")
    finally:
        ESTADO = guardado

    for f in fallos:
        print("  FALLA:", f)
    print(f"selftest: {casos - len(fallos)}/{casos}"
          + (" OK" if not fallos else f"  ({len(fallos)} fallo(s))"))
    return 1 if fallos else 0


# --------------------------------------------------------------- whatsapp ---
# Tercer canal (14-ago): avisar por WhatsApp al numero del operador via el
# puente de soporte (REST local del server). El destino NO vive aqui: este
# script es publico, asi que sale de la config privada (vigilancia.whatsapp.
# destino) o del entorno (WA_VIGIA_WA_DEST). Sin destino, revienta; no se
# inventa un numero, que seria el peor modo de fallo (avisar a quien no es).
def _post_json(endpoint, cuerpo):
    import urllib.request
    req = urllib.request.Request(
        endpoint, data=cuerpo, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode()


def cuerpo_whatsapp(silencios, cobertura, estados=None, ahora=None):
    """Aviso corto para WhatsApp: el asunto y una linea por silencio nuevo.

    Reusa `asunto_aviso` para no tener dos definiciones del encabezado, y agrega
    los sensores caidos, porque un sensor muerto ES la noticia."""
    lineas = [asunto_aviso(silencios, cobertura, estados)]
    for s in silencios:
        linea = f"- {s['quien']}: {s['minutos']} min sin respuesta."
        if s.get("texto"):
            linea += f" {s['texto']}"
        lineas.append(linea)
    for c in (cobertura or []):
        if c.get("falla"):
            lineas.append(f"- sensor caido: {c['texto']}")
    return "\n".join(lineas)


def avisa_whatsapp(cfg, silencios, cobertura, estados=None, ahora=None,
                   poster=None):
    """Manda el aviso por WhatsApp al numero del operador. Devuelve la respuesta
    cruda del puente. `poster` se inyecta en las pruebas para no tocar la red.

    El destino NUNCA se codifica aqui: sale de WA_VIGIA_WA_DEST o de
    vigilancia.whatsapp.destino en la config privada. Sin destino, SystemExit,
    igual que un canal invalido: fallar fuerte, nunca avisar a un numero de mas."""
    vig = (cfg.get("vigilancia") or {}).get("whatsapp") or {}
    destino = os.environ.get("WA_VIGIA_WA_DEST") or vig.get("destino")
    if not destino:
        raise SystemExit(
            "falta el destino del aviso por WhatsApp: pon vigilancia.whatsapp."
            "destino en la config, o WA_VIGIA_WA_DEST en el entorno")
    endpoint = os.environ.get("WA_VIGIA_WA_ENDPOINT",
                              "http://127.0.0.1:8081/api/send")
    cuerpo = json.dumps(
        {"recipient": str(destino),
         "message": cuerpo_whatsapp(silencios, cobertura, estados, ahora)}
    ).encode()
    return (poster or _post_json)(endpoint, cuerpo)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--seco", action="store_true",
                   help="calcula e imprime el aviso, sin publicar ni marcar")
    a = p.parse_args()
    if a.selftest:
        sys.exit(selftest())

    canal = canal_activo()
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    ahora = datetime.now(timezone.utc)
    cobertura, estados = [], []
    silencios = (revisa(cfg, ahora, estados, cobertura)
                 + revisa_correo(cfg, ahora, cobertura=cobertura,
                                 estados=estados))
    for c in cobertura:
        print(f"COBERTURA: {c['texto']}")

    if a.seco:
        # Ni publica ni marca nada: sirve para ver el aviso exacto que saldria,
        # incluido el bloque, sin gastar una alerta real ni consumir el
        # anti-repeticion.
        host = os.uname().nodename
        print("ASUNTO: " + asunto_aviso(silencios, cobertura, estados))
        print(cuerpo_aviso(silencios, cobertura, host, estados, ahora))
        sys.exit(0)

    # Un sensor caido entra a la misma cola que un silencio, con su propio id.
    # Asi la degradacion sale por el mismo canal, con la misma anti-repeticion,
    # y NO depende de que ademas haya un silencio de WhatsApp para enterarse.
    # La clave del anti-repeticion lleva el peldaño pegado al id. Ver `escalon`:
    # con el id pelado, un silencio ya avisado no volvia a gritar nunca.
    for s in silencios:
        s["clave"] = f"{s['id']}#e{escalon(s['minutos'])}"
    ids = [s["clave"] for s in silencios]
    id_falla = id_degradacion(cobertura)
    if id_falla:
        ids.append(id_falla)
    nuevos = sin_avisar(ids)

    for s in silencios:
        marca = "AVISO" if s["clave"] in nuevos else "(ya avisado)"
        print(f"{marca}  {s['quien']}: lleva {s['minutos']} min sin respuesta "
              f"desde {s['desde']}  ->  {s['texto']}")

    # Solo se avisa por algo NUEVO, para no repetir el mismo aviso cada vuelta
    # del temporizador. La excepcion es el PULSO: cada cierto rato el estado
    # completo se republica aunque no haya novedad, porque un tablero sin dato
    # fresco no puede pintar verde. Solo en `canario`: en `gmail` avisar es
    # salir con error y eso mandaria un correo cada media hora.
    pulso = canal == "canario" and toca_pulso(ahora)
    if not nuevos and not pulso:
        if not silencios:
            print("sin silencios pendientes")
        sys.exit(0)

    if canal == "gmail":
        # El correo lo manda systemd por OnFailure. Salir con error ES el aviso.
        marca_avisados(nuevos)
        sys.exit(1)

    frescos = [s for s in silencios if s["clave"] in nuevos]

    if canal == "whatsapp":
        try:
            avisa_whatsapp(cfg, frescos, cobertura, estados=estados,
                           ahora=ahora)
        except Exception as e:
            # Sin marcar: el silencio se reintenta la proxima vuelta. Sale con
            # error para que OnFailure levante el respaldo, la misma boca por
            # otro camino, igual que canario.
            print(f"FALLO el aviso por WhatsApp: {e}", file=sys.stderr)
            sys.exit(1)
        marca_avisados(nuevos)
        print(f"aviso enviado por WhatsApp, {len(frescos)} silencio(s) nuevo(s)")
        sys.exit(0)

    try:
        mid = avisa_canario(cfg, frescos, cobertura, estados=estados,
                            ahora=ahora)
    except Exception as e:
        # Sin marcar: el silencio se reintenta en la siguiente vuelta. Y se sale
        # con error para que OnFailure levante el respaldo, que es la misma
        # boca por otro camino.
        print(f"FALLO el aviso al canario: {e}", file=sys.stderr)
        sys.exit(1)
    marca_avisados(nuevos)
    if pulso:
        marca_pulso(ahora)
    print(f"aviso publicado al canario (MessageId {mid}), "
          f"{len(estados)} vigilado(s) en el bloque")
    sys.exit(0)


if __name__ == "__main__":
    main()
