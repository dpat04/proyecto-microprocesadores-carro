"""Servidor web del carro MT-7003, Grupo 6. Raspberry Pi 5."""
import hmac
import secrets
import signal
from threading import RLock
from time import monotonic

from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit
import interfaz_hardware as hw

app = Flask(__name__)
# Mismo origen: no habilitar CORS abierto.
socketio = SocketIO(app, async_mode='threading')
PIN_CONTROL = f'{secrets.randbelow(1000000):06d}'
TIMEOUT = 1.2  # segundos sin latido del navegador
PERIODO = 0.1
lock = RLock()
owner = None
ultimo_latido = 0.0
armado = False
pendiente_fin = True  # detener antes de empezar a sondear
ultimo_estado = None
ultimo_sondeo = 0.0
aviso = 'Esperando comunicación I2C'
config = None  # el protocolo no permite leer la asociación actual
ruta = None
ajustes = None
COLORES = ('rojo', 'verde', 'azul')


def snapshot():
    with lock:
        datos = dict(ultimo_estado) if ultimo_estado is not None else {
            'conectado': False, 'estado': None, 'estado_texto': 'SIN DATOS',
            'moviendo': None, 'bateria': None, 'color': None,
            'color_codigo': None, 'conteo': dict.fromkeys(COLORES),
            'sensores': [None] * 5, 'patron': None, 'manual': None,
            'vel_alta': None, 'bifurcacion': None,
            'error': None, 'error_texto': ''
        }
        datos.update(config=dict(config) if config is not None else None,
                     direccion=ruta, ajustes=dict(ajustes) if ajustes is not None else None,
                     control_ocupado=owner is not None,
                     pendiente_fin=pendiente_fin, aviso=aviso)
        return datos


def fallo_locked(mensaje):
    global ultimo_estado, armado, pendiente_fin, aviso
    ultimo_estado = None
    armado = False
    pendiente_fin = True
    aviso = mensaje


def fin_locked(mensaje='FIN solicitado'):
    global armado, pendiente_fin, aviso, ultimo_estado
    armado = False
    pendiente_fin = True
    aviso = mensaje
    # No declarar detenido hasta recibir una trama válida con estado 0.
    try:
        hw.enviar_fin()
    except OSError as exc:
        ultimo_estado = None
        aviso = f'{mensaje}. No se pudo enviar FIN: {exc}'


def vencer_control_locked():
    global owner
    if owner is not None and monotonic() - ultimo_latido >= TIMEOUT:
        owner = None
        fin_locked('Latido del navegador perdido; parada solicitada.')


def exigir_control_locked():
    vencer_control_locked()
    if owner != request.sid:
        raise ValueError('Autorice el control con el PIN y mantenga activo el navegador.')


def exigir_datos_locked(detenido=False):
    if (pendiente_fin or ultimo_estado is None or
            monotonic() - ultimo_sondeo > 0.5):
        raise ValueError('Sin estado reciente del carro o parada pendiente.')
    if detenido and ultimo_estado['estado'] != 0:
        raise ValueError('Presione FIN y espere a que el carro esté detenido.')


def respuesta_error(exc):
    emit('error_msg', str(exc))
    return {'ok': False, 'error': str(exc)}


def sondear_una_vez():
    global ultimo_estado, ultimo_sondeo, pendiente_fin, aviso, armado
    with lock:
        vencer_control_locked()
        try:
            # Si FIN falla, NO leer: el sondeo podría alimentar el watchdog
            # del ESP32 y prolongar un movimiento no autorizado.
            if pendiente_fin:
                hw.enviar_fin()
            datos = hw.leer_estado()
            ultimo_sondeo = monotonic()
            if datos['estado'] not in (0, 1, 2, 3):
                raise OSError('Estado I2C desconocido')
            ultimo_estado = datos
            if pendiente_fin:
                if datos['estado'] == 0:
                    pendiente_fin = False
                    aviso = 'Carro detenido; comunicación OK.'
                else:
                    aviso = 'Esperando confirmación de parada.'
            elif not armado and datos['estado'] != 0:
                fin_locked('Movimiento no autorizado; parada solicitada.')
            else:
                aviso = ''
        except OSError as exc:
            fallo_locked(f'Error I2C: {exc}. Parada pendiente.')


def difundir_estado():
    while True:
        sondear_una_vez()
        datos = snapshot()
        socketio.emit('estado', datos)
        socketio.emit('conteo', datos['conteo'])
        socketio.sleep(PERIODO)


@app.route('/')
def index():
    return render_template('index.html')


@socketio.on('connect')
def on_connect():
    emit('estado', snapshot())


@socketio.on('autorizar')
def on_autorizar(data=None):
    global owner, ultimo_latido
    with lock:
        vencer_control_locked()
        pin = data.get('pin') if isinstance(data, dict) else None
        if not isinstance(pin, str) or not hmac.compare_digest(pin.encode(), PIN_CONTROL.encode()):
            return respuesta_error(ValueError('PIN incorrecto.'))
        if owner is not None and owner != request.sid:
            return respuesta_error(ValueError('Otro navegador tiene el control.'))
        owner = request.sid
        ultimo_latido = monotonic()
        return {'ok': True}


@socketio.on('latido')
def on_latido(data=None):
    global ultimo_latido
    with lock:
        vencer_control_locked()
        if owner != request.sid:
            return {'ok': False}
        ultimo_latido = monotonic()
        return {'ok': True}


@socketio.on('disconnect')
def on_disconnect(reason=None):
    global owner
    with lock:
        if owner == request.sid:
            owner = None
            fin_locked('Navegador desconectado; parada solicitada.')


def comando(accion, detenido=False, necesita_datos=True):
    with lock:
        try:
            exigir_control_locked()
            if necesita_datos:
                exigir_datos_locked(detenido)
            accion()
        except (ValueError, KeyError, TypeError) as exc:
            return respuesta_error(exc)
        except OSError as exc:
            fallo_locked(f'Error I2C al enviar comando: {exc}')
            return respuesta_error(exc)
        return {'ok': True}  # enviado, no equivale a confirmación del firmware


@socketio.on('inicio')
def on_inicio(data=None):
    def accion():
        global armado
        hw.enviar_inicio()
        armado = True
    return comando(accion, detenido=True)


@socketio.on('fin')
def on_fin(data=None):
    # Cualquier navegador conectado puede solicitar una parada, no movimiento.
    with lock:
        fin_locked()
    return {'ok': True, 'mensaje': 'Parada solicitada; espere confirmación.'}


@socketio.on('configurar')
def on_configurar(data=None):
    def accion():
        global config, ruta
        if not isinstance(data, dict):
            raise ValueError('Configuración inválida.')
        nueva = {c: data.get(c) for c in COLORES}
        if any(not isinstance(v, str) or v not in hw.ACCIONES for v in nueva.values()) or len(set(nueva.values())) != 3:
            raise ValueError('Cada color debe tener una acción válida y diferente.')
        nueva_ruta = data.get('direccion')
        if nueva_ruta is not None and nueva_ruta not in ('izquierda', 'derecha'):
            raise ValueError('Ruta inválida.')
        config = None
        hw.configurar_colores(nueva)
        config = nueva
        if nueva_ruta is not None:
            ruta = None
            hw.cambiar_ruta(nueva_ruta)
            ruta = nueva_ruta
    return comando(accion, detenido=True)


@socketio.on('ruta')
def on_ruta(data=None):
    def accion():
        global ruta
        valor = data.get('direccion') if isinstance(data, dict) else None
        if valor not in ('izquierda', 'derecha'):
            raise ValueError('Ruta inválida.')
        ruta = None
        hw.cambiar_ruta(valor)
        ruta = valor
    return comando(accion)


@socketio.on('velocidad')
def on_velocidad(data=None):
    def accion():
        hw.cambiar_velocidad(data.get('alta') if isinstance(data, dict) else None)
    return comando(accion)


@socketio.on('mover')
def on_mover(data=None):
    def accion():
        if not armado or ultimo_estado['estado'] == 0:
            raise ValueError('Presione INICIO antes de mover el carro.')
        hw.mover(data.get('direccion') if isinstance(data, dict) else None)
    return comando(accion)


@socketio.on('ajustar')
def on_ajustar(data=None):
    def accion():
        global ajustes
        if not isinstance(data, dict):
            raise ValueError('Ajustes inválidos.')
        kp, kd, vb, tr = (data.get(k) for k in ('kp', 'kd', 'vb', 'tr'))
        if any(type(x) is not int for x in (kp, kd, vb, tr)) or not (
                0 <= kp <= 255 and 0 <= kd <= 255 and 15 <= vb <= 60 and -25 <= tr <= 25):
            raise ValueError('Rangos: Kp/Kd 0–255; velocidad 15–60; compensación -25–25.')
        ajustes = None
        hw.ajustar_pd(kp, kd, vb)
        hw.ajustar_compensacion(tr)
        ajustes = dict(kp=kp, kd=kd, vb=vb, tr=tr)
    return comando(accion, detenido=True)


def terminar(signum, frame):
    raise SystemExit(0)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, terminar)
    print(f'PIN de control: {PIN_CONTROL}', flush=True)
    print('Solo para pruebas en una red local de confianza.', flush=True)
    try:
        socketio.start_background_task(difundir_estado)
        socketio.run(app, host='0.0.0.0', port=5000, debug=False,
                     use_reloader=False, allow_unsafe_werkzeug=True)
    finally:
        with lock:
            fin_locked('Servidor cerrado')
            hw.cerrar()
