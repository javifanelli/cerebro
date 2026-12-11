#!/usr/bin/env python3
"""
Conseguir la maquina gratis de Oracle (VM.Standard.A1.Flex) para el cerebro de Trumi.

En muchas regiones Oracle casi nunca tiene lugar libre para las maquinas A1 gratis
("Out of host capacity"). Este programa la pide una y otra vez hasta que sale, y
cuando sale avisa por Telegram con la IP publica.

Pensado para correr 24/7 en la Raspberry (ver README.md). Solo pide formas
"Always Free" (como mucho 4 OCPU y 24 GB en total), asi que no deberia costar nada.

Uso:
    venv/bin/python conseguir_maquina.py            # intenta hasta que sale
    venv/bin/python conseguir_maquina.py --probar   # revisa todo y manda un Telegram de prueba, sin pedir la maquina

Mientras busca, si le escribis al bot de Telegram (por ejemplo /estado) te contesta como
va: cuantos intentos lleva y cuando fue el ultimo. Solo le contesta al chat de config.json.
"""
import json
import logging
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import oci

AQUI = os.path.dirname(os.path.abspath(__file__))
FORMA = 'VM.Standard.A1.Flex'
MAX_OCPU_GRATIS = 4                 # lo "Always Free" de Ampere: 4 OCPU y 24 GB en total
MAX_GB_GRATIS = 24

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('oracle')

# Como va la busqueda (lo lee el que contesta por Telegram, desde otro hilo)
estado = {
    'fase': 'arrancando',        # arrancando, buscando, prendiendo, conseguida, frenado
    'desde': time.time(),
    'intentos': 0,
    'ultimo_intento': None,      # hora del ultimo pedido a Oracle
    'ultimo_resultado': '',      # que contesto Oracle
}
candado = threading.Lock()


def anotar(**cambios):
    with candado:
        estado.update(cambios)


def hora(t) -> str:
    return time.strftime('%d/%m %H:%M:%S', time.localtime(t)) if t else 'todavia ninguno'


# ─── Configuracion ───────────────────────────────────────────────────────────

def leer_config() -> dict:
    ruta = os.path.join(AQUI, 'config.json')
    if not os.path.exists(ruta):
        log.error('Falta config.json: copia config.ejemplo.json como config.json y completalo')
        sys.exit(2)
    with open(ruta, encoding='utf-8') as f:
        cfg = json.load(f)
    for forma in cfg.get('tamanos', []):
        if forma['ocpu'] > MAX_OCPU_GRATIS or forma['memoria_gb'] > MAX_GB_GRATIS:
            log.error('En "tamanos" hay uno mas grande que lo gratis (4 OCPU, 24 GB): no lo pido')
            sys.exit(2)
    return cfg


# ─── Telegram ────────────────────────────────────────────────────────────────

def telegram(cfg: dict, metodo: str, datos: dict, espera_s=20):
    """Llama a la API de Telegram y devuelve lo que contesta (o None si fallo).
    Los errores se anotan sin el token."""
    datos = urllib.parse.urlencode(datos).encode('utf-8')
    try:
        url = 'https://api.telegram.org/bot%s/%s' % (cfg['telegram_token'], metodo)
        return json.loads(urllib.request.urlopen(url, datos, timeout=espera_s).read().decode('utf-8'))
    except urllib.error.HTTPError as e:        # Telegram explica que paso
        try:
            motivo = json.loads(e.read().decode('utf-8')).get('description', '')
        except Exception:
            motivo = ''
        log.warning('Telegram (%s): %s %s', metodo, e.code, motivo)
    except Exception as e:
        log.warning('Telegram (%s): %s', metodo, type(e).__name__)
    return None


def avisar(cfg: dict, texto: str):
    """Manda un mensaje por Telegram. Si falla, solo lo anota (no corta el programa)."""
    if not cfg.get('telegram_token') or not cfg.get('telegram_chat_id'):
        log.warning('Telegram sin configurar; el mensaje era: %s', texto)
        return
    telegram(cfg, 'sendMessage', {'chat_id': cfg['telegram_chat_id'], 'text': texto})


def resumen() -> str:
    with candado:
        e = dict(estado)
    fases = {
        'arrancando': 'Arrancando (buscando la red y la imagen)',
        'buscando': 'Buscando la maquina',
        'prendiendo': '¡La consegui! Esperando a que prenda',
        'conseguida': '¡Maquina conseguida!',
        'frenado': 'Frenado',
    }
    horas = (time.time() - e['desde']) / 3600
    return ('%s.\nIntentos: %d (en %.1f horas)\nUltimo intento: %s\nResultado: %s'
            % (fases.get(e['fase'], e['fase']), e['intentos'], horas,
               hora(e['ultimo_intento']), e['ultimo_resultado'] or '-'))


def escuchar_telegram(cfg: dict):
    """Contesta el estado a cualquier mensaje que llegue del chat de config.json.
    Corre en su propio hilo; a los mensajes de otros chats no les contesta."""
    mi_chat = str(cfg['telegram_chat_id'])
    # Saltear los mensajes viejos (los de antes de arrancar)
    r = telegram(cfg, 'getUpdates', {'offset': -1, 'timeout': 0})
    proximo = r['result'][-1]['update_id'] + 1 if r and r.get('result') else 0
    while True:
        r = telegram(cfg, 'getUpdates', {'offset': proximo, 'timeout': 50}, espera_s=60)
        if r is None:                          # sin internet, o un error: esperar un poco
            time.sleep(30)
            continue
        for u in r.get('result', []):
            proximo = u['update_id'] + 1
            chat = str(u.get('message', {}).get('chat', {}).get('id', ''))
            if chat == mi_chat:
                avisar(cfg, resumen())
            elif chat:
                log.warning('Me escribieron de otro chat (%s): no contesto', chat)


# ─── Oracle ──────────────────────────────────────────────────────────────────

class Oracle:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.oci = oci.config.from_file(os.path.expanduser(cfg.get('oci_config', '~/.oci/config')))
        oci.config.validate_config(self.oci)
        # El compartimento: si no se dice otro, el principal (el "root", que es el tenancy)
        self.compartimento = cfg.get('compartimento') or self.oci['tenancy']
        self.identidad = oci.identity.IdentityClient(self.oci)
        self.compute = oci.core.ComputeClient(self.oci)
        self.red = oci.core.VirtualNetworkClient(self.oci)

    def zona(self) -> str:
        zonas = self.identidad.list_availability_domains(self.compartimento).data
        return zonas[0].name

    def imagen(self) -> str:
        imagenes = self.compute.list_images(
            self.compartimento,
            operating_system='Canonical Ubuntu',
            operating_system_version=self.cfg.get('ubuntu', '24.04'),
            shape=FORMA, sort_by='TIMECREATED', sort_order='DESC').data
        if not imagenes:
            raise RuntimeError('No encontre la imagen de Ubuntu %s para %s' % (self.cfg.get('ubuntu', '24.04'), FORMA))
        return imagenes[0].id

    def subred(self) -> str:
        if self.cfg.get('subred'):
            return self.cfg['subred']
        publicas = [s for s in self.red.list_subnets(self.compartimento).data
                    if not s.prohibit_public_ip_on_vnic and s.lifecycle_state == 'AVAILABLE']
        if not publicas:
            raise RuntimeError('No hay ninguna subred publica: crea una red con el asistente (ver README.md)')
        return publicas[0].id

    def ya_existe(self):
        """Si ya hay una maquina con este nombre (que no este borrada), la devuelve"""
        for m in self.compute.list_instances(self.compartimento, display_name=self.cfg['nombre']).data:
            if m.lifecycle_state not in ('TERMINATED', 'TERMINATING'):
                return m
        return None

    def pedir(self, zona, imagen, subred, ocpu, memoria_gb):
        detalles = oci.core.models.LaunchInstanceDetails(
            availability_domain=zona,
            compartment_id=self.compartimento,
            display_name=self.cfg['nombre'],
            shape=FORMA,
            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=ocpu, memory_in_gbs=memoria_gb),
            source_details=oci.core.models.InstanceSourceViaImageDetails(image_id=imagen),
            create_vnic_details=oci.core.models.CreateVnicDetails(subnet_id=subred, assign_public_ip=True),
            metadata={'ssh_authorized_keys': self.cfg['_llave_publica']},
        )
        return self.compute.launch_instance(detalles).data

    def esperar_ip(self, maquina) -> str:
        """Espera a que la maquina este prendida y devuelve su IP publica"""
        oci.wait_until(self.compute, self.compute.get_instance(maquina.id), 'lifecycle_state', 'RUNNING',
                       max_wait_seconds=900)
        enlaces = self.compute.list_vnic_attachments(self.compartimento, instance_id=maquina.id).data
        return self.red.get_vnic(enlaces[0].vnic_id).data.public_ip or '(sin IP publica)'


# ─── El programa ─────────────────────────────────────────────────────────────

def main():
    cfg = leer_config()
    llave = cfg['llave_publica'].strip()       # la llave misma ("ssh-ed25519 AAAA...") o la ruta a un .pub
    if not llave.startswith('ssh-'):
        with open(os.path.expanduser(llave), encoding='utf-8') as f:
            llave = f.read().strip()
    cfg['_llave_publica'] = llave
    tamanos = cfg.get('tamanos') or [{'ocpu': 4, 'memoria_gb': 24}]
    espera = max(60, int(cfg.get('espera_s', 90)))  # menos de 60 s y Oracle se enoja (429)
    pausa_tamanos = 20                         # entre un tamaño y el otro, para no pedir de golpe
    castigo = 0                                # espera de mas cuando Oracle dice "muy seguido" (429)

    if not '--probar' in sys.argv and cfg.get('telegram_token') and cfg.get('telegram_chat_id'):
        threading.Thread(target=escuchar_telegram, args=(cfg,), daemon=True).start()

    o = Oracle(cfg)
    zona, imagen, subred = o.zona(), o.imagen(), o.subred()
    log.info('Zona %s, imagen y subred encontradas. Tamanos a probar: %s', zona,
             ', '.join('%d OCPU/%d GB' % (t['ocpu'], t['memoria_gb']) for t in tamanos))

    if '--probar' in sys.argv:
        avisar(cfg, 'Prueba: el buscador de la maquina de Oracle esta bien configurado.')
        log.info('Todo bien configurado (no pedi ninguna maquina)')
        return

    existente = o.ya_existe()
    if existente:
        anotar(fase='conseguida')
        log.info('Ya existe una maquina "%s" (%s): no pido otra', cfg['nombre'], existente.lifecycle_state)
        return

    anotar(fase='buscando')
    avisar(cfg, 'Empece a buscar la maquina de Oracle. Te aviso cuando salga.\n'
                'Escribime cualquier cosa (por ejemplo /estado) y te cuento como va.')
    intentos, ultimo_resumen = 0, time.time()
    while True:
        for n, t in enumerate(tamanos):
            if n > 0:
                time.sleep(pausa_tamanos)
            intentos += 1
            anotar(intentos=intentos, ultimo_intento=time.time())
            try:
                maquina = o.pedir(zona, imagen, subred, t['ocpu'], t['memoria_gb'])
            except oci.exceptions.ServiceError as e:
                anotar(ultimo_resultado='%d OCPU/%d GB: %s %s' % (t['ocpu'], t['memoria_gb'], e.status,
                                                                    (e.message or e.code or '').strip()))
                if e.status == 429:                # pedimos muy seguido: cada vez esperar mas (hasta 30 min)
                    castigo = min(max(castigo * 2, espera * 2), 30 * 60)
                    log.warning('Oracle dice que pedimos muy seguido; la proxima vuelta espero %d s mas', castigo)
                    break                          # no probar el otro tamaño ahora
                castigo = 0
                if e.status == 500 or 'capacity' in (e.message or '').lower():
                    log.info('Sin lugar para %d OCPU/%d GB (intento %d)', t['ocpu'], t['memoria_gb'], intentos)
                    continue
                if e.code == 'LimitExceeded':      # ya hay maquinas A1 usando lo gratis
                    anotar(fase='frenado')
                    avisar(cfg, 'Oracle dice que ya se uso todo lo gratis de Ampere (LimitExceeded). Paro.')
                    log.error('LimitExceeded: %s', e.message)
                    return
                if e.status in (401, 404):         # clave o datos mal: no tiene sentido seguir
                    avisar(cfg, 'El buscador de Oracle se freno: %s (%s). Revisa la configuracion.' % (e.code, e.status))
                    log.error('%s %s: %s', e.status, e.code, e.message)
                    sys.exit(2)                    # 2: configuracion mal, el servicio no reintenta
                log.warning('Error de Oracle %s %s: %s', e.status, e.code, e.message)
                continue
            except Exception as e:                 # sin internet, etc.: seguir intentando
                anotar(ultimo_resultado='sin conexion con Oracle (%s)' % type(e).__name__)
                log.warning('No pude hablar con Oracle (%s)', e)
                continue

            anotar(fase='prendiendo', ultimo_resultado='%d OCPU/%d GB: ¡salio!' % (t['ocpu'], t['memoria_gb']))
            log.info('¡Salio! %d OCPU/%d GB. Esperando a que prenda...', t['ocpu'], t['memoria_gb'])
            try:
                ip = o.esperar_ip(maquina)
            except Exception as e:
                ip = '(no la pude averiguar: %s)' % type(e).__name__
            avisar(cfg, '¡Conseguimos la maquina de Oracle! %d OCPU y %d GB, despues de %d intentos.\n'
                        'IP publica: %s\nPara entrar: ssh -i ~/.ssh/oracle ubuntu@%s'
                   % (t['ocpu'], t['memoria_gb'], intentos, ip, ip))
            anotar(fase='conseguida')
            log.info('Listo, ya avise por Telegram')
            return

        # Un resumen por Telegram una vez por dia, para saber que sigue vivo
        if time.time() - ultimo_resumen > 24 * 3600:
            avisar(cfg, 'Sigo buscando la maquina de Oracle (%d intentos hasta ahora).' % intentos)
            ultimo_resumen = time.time()
        if castigo:
            anotar(ultimo_resultado=estado['ultimo_resultado'] + ' (espero %d min de mas)' % (castigo // 60))
        time.sleep(espera + castigo + random.randint(0, 30))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
