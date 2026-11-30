"""Comunicación I2C real — MT-7003, Grupo 6.
Raspberry Pi 5 (maestro), ESP32-S3 (esclavo 0x42).
"""
from smbus2 import SMBus, i2c_msg
from threading import Lock

BUS_I2C = 1
DIR_ESP = 0x42
PERIODO_MS = 100
_lock = Lock()
_bus = None

CMD_INICIO, CMD_FIN, CMD_CONFIG, CMD_RUTA, CMD_VEL, CMD_MOVER, CMD_AJUSTE, CMD_COMPENS = range(1, 9)
DIR_ADELANTE, DIR_ATRAS, DIR_IZQ, DIR_DER, DIR_GIRO_IZQ, DIR_GIRO_DER = range(6)
ACCIONES = {'frenar': 0, 'retroceder': 1, 'velocidad': 2}
ESTADOS = {0: 'DETENIDO', 1: 'AVANZANDO', 2: 'FRENANDO', 3: 'RETROCEDIENDO'}
COLORES = {0: 'NINGUNO', 1: 'PISO', 2: 'LINEA', 3: 'ROJO', 4: 'VERDE', 5: 'AZUL', 15: 'DESCONOCIDO'}
ERRORES = {
    0: '',
    1: 'No se puede configurar mientras el carro se mueve.',
    2: 'Trama inválida: error de checksum.',
    3: 'Comando inválido.',
    4: 'Choque detectado. Carro detenido.',
    5: 'Se perdió la comunicación con la Raspberry.',
    6: 'Presione INICIO antes de mover el carro.',
    7: 'Sensor de línea sin calibrar.',
    8: 'Línea perdida. Carro detenido.',
    9: 'Sensor de color sin calibrar o sin respuesta.'
}


def obtener_bus():
    global _bus
    if _bus is None:
        _bus = SMBus(BUS_I2C)
    return _bus


def enviar(cmd, a1=0, a2=0, a3=0):
    datos = [cmd, a1, a2, a3]
    if any(type(x) is not int or not 0 <= x <= 255 for x in datos):
        raise ValueError('Los datos deben ser bytes válidos.')
    trama = datos + [cmd ^ a1 ^ a2 ^ a3]
    with _lock:
        obtener_bus().i2c_rdwr(i2c_msg.write(DIR_ESP, trama))


def leer_estado():
    with _lock:
        mensaje = i2c_msg.read(DIR_ESP, 8)
        obtener_bus().i2c_rdwr(mensaje)
        d = list(mensaje)
    checksum = 0
    for byte in d[:7]:
        checksum ^= byte
    if checksum != d[7]:
        raise OSError('Checksum I2C incorrecto.')
    codigo_error = d[1] & 0x0F
    codigo_color = d[1] >> 4
    patron = d[6] & 0x1F
    return {
        'conectado': True,
        'estado': d[0],
        'estado_texto': ESTADOS.get(d[0], 'DESCONOCIDO'),
        'moviendo': d[0] != 0,
        'error': codigo_error,
        'error_texto': ERRORES.get(codigo_error, f'Error {codigo_error}'),
        'color_codigo': codigo_color,
        'color': COLORES.get(codigo_color, 'DESCONOCIDO'),
        'conteo': {'rojo': d[2], 'verde': d[3], 'azul': d[4]},
        'bateria': d[5] / 10.0,
        'vel_alta': bool((d[6] >> 7) & 1),
        'manual': bool((d[6] >> 6) & 1),
        'bifurcacion': bool((d[6] >> 5) & 1),
        'patron': patron,
        'sensores': [bool((patron >> i) & 1) for i in range(5)]
    }


def enviar_inicio():
    enviar(CMD_INICIO)


def enviar_fin():
    enviar(CMD_FIN)


def configurar_colores(config):
    valores = [ACCIONES[config[c]] for c in ('rojo', 'verde', 'azul')]
    if len(set(valores)) != 3:
        raise ValueError('Cada color debe tener una acción diferente.')
    enviar(CMD_CONFIG, *valores)


def cambiar_ruta(direccion):
    if direccion not in ('izquierda', 'derecha'):
        raise ValueError('Ruta inválida.')
    enviar(CMD_RUTA, 0 if direccion == 'izquierda' else 1)


def cambiar_velocidad(alta):
    if type(alta) is not bool:
        raise ValueError('La velocidad alta debe ser un valor booleano.')
    enviar(CMD_VEL, int(alta))


def mover(direccion):
    if type(direccion) is not int or direccion not in range(6):
        raise ValueError('Dirección inválida.')
    enviar(CMD_MOVER, direccion)


def ajustar_pd(kp, kd, velocidad_baja):
    if any(type(x) is not int for x in (kp, kd, velocidad_baja)) or not (
        0 <= kp <= 255 and 0 <= kd <= 255 and 15 <= velocidad_baja <= 60
    ):
        raise ValueError('Ajustes PD fuera de rango.')
    enviar(CMD_AJUSTE, kp, kd, velocidad_baja)


def ajustar_compensacion(compensacion):
    if type(compensacion) is not int or not -25 <= compensacion <= 25:
        raise ValueError('Compensación fuera de rango.')
    enviar(CMD_COMPENS, compensacion & 0xFF)


def leer_conteo_colores():
    return leer_estado()['conteo']


def cerrar():
    global _bus
    with _lock:
        if _bus is not None:
            _bus.close()
            _bus = None
