# core/crypto_login.py
"""
Cifrado de la contraseña en el login/registro.

El navegador cifra la contraseña con la llave PÚBLICA RSA (RSA-OAEP + SHA-256)
antes de enviarla, así en el POST solo viaja un texto cifrado ilegible.
El servidor la descifra con la llave PRIVADA y luego la compara/hashea con bcrypt.

Dentro del mensaje cifrado va también un timestamp (t), para que un POST
capturado no se pueda reutilizar después de unos minutos (anti-replay).

Llave privada:
  1) Variable de entorno LOGIN_RSA_PRIVATE_KEY (PEM), recomendado en producción.
  2) Si no existe, se genera una vez y se guarda en login_rsa_private.pem
     (en .gitignore, nunca subirla al repo).
"""
import base64
import json
import os
import time

import bcrypt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from django.conf import settings

VENTANA_SEGUNDOS = 300  # validez del mensaje cifrado (5 min)
_RUTA_LLAVE = os.path.join(settings.BASE_DIR, 'login_rsa_private.pem')
_llave_privada = None


def _cargar_llave():
    global _llave_privada
    if _llave_privada is not None:
        return _llave_privada

    pem = os.environ.get('LOGIN_RSA_PRIVATE_KEY')
    if pem:
        pem = pem.replace('\\n', '\n').encode()
    elif os.path.exists(_RUTA_LLAVE):
        with open(_RUTA_LLAVE, 'rb') as f:
            pem = f.read()
    else:
        nueva = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = nueva.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        with open(_RUTA_LLAVE, 'wb') as f:
            f.write(pem)

    _llave_privada = serialization.load_pem_private_key(pem, password=None)
    return _llave_privada


def llave_publica_pem():
    return _cargar_llave().public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


class ContrasenaInvalida(Exception):
    pass


def descifrar_contrasena(cifrada_b64):
    """Recibe el base64 enviado por el navegador y devuelve la contraseña en claro."""
    try:
        cifrado = base64.b64decode(cifrada_b64)
        claro = _cargar_llave().decrypt(
            cifrado,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        datos = json.loads(claro.decode('utf-8'))
        contrasena, t = datos['p'], int(datos['t']) / 1000
    except Exception:
        raise ContrasenaInvalida('No se pudo descifrar la contraseña')

    if abs(time.time() - t) > VENTANA_SEGUNDOS:
        raise ContrasenaInvalida('La solicitud expiró, intenta de nuevo')
    return contrasena


def obtener_contrasena(datos, campo_plano, campo_cifrado='contrasena_cifrada'):
    """
    Saca la contraseña de un dict (request.POST o JSON).
    Usa el campo cifrado si viene; si no, el campo en texto plano
    (para clientes como Postman o navegadores sin Web Crypto).
    """
    cifrada = datos.get(campo_cifrado)
    if cifrada:
        return descifrar_contrasena(cifrada)
    return datos.get(campo_plano, '')


def hashear(contrasena):
    return bcrypt.hashpw(contrasena.encode('utf-8'), bcrypt.gensalt(12)).decode('utf-8')


def verificar_usuario(usuario, contrasena):
    """
    Verifica la contraseña de un Usuario. Soporta:
      - password_hash con bcrypt (formato nuevo)
      - contrasena con bcrypt (datos importados)
      - contrasena en texto plano (usuarios antiguos) -> se migra a bcrypt
    """
    if not usuario or not contrasena:
        return False
    pw = contrasena.encode('utf-8')

    if usuario.password_hash:
        try:
            return bcrypt.checkpw(pw, usuario.password_hash.encode('utf-8'))
        except ValueError:
            return False

    guardada = usuario.contrasena or ''
    if guardada.startswith('$2'):
        try:
            ok = bcrypt.checkpw(pw, guardada.encode('utf-8'))
        except ValueError:
            ok = False
    else:
        ok = bool(guardada) and guardada == contrasena

    if ok:  # migrar al formato seguro
        usuario.password_hash = guardada if guardada.startswith('$2') else hashear(contrasena)
        usuario.contrasena = ''
        usuario.save()
    return ok
