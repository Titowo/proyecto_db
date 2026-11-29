import uuid
import boto3
from botocore.config import Config
from django.conf import settings

ALLOWED_MIME_TYPES = {
    'image/jpeg': 'jpg',
    'image/png' : 'png',
    'image/webp': 'webp',
}
MAX_PHOTO_BYTES = 5 * 1024 * 1024 # 5MB max por foto

def _get_s3_client():
    return boto3.client(
        service_name='s3',
        endpoint_url=settings.R2_ENDPOINT_URL,
        aws_access_key_id=settings.R2_ACCESS_KEY_ID,
        aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
        config=Config(signature_version='s3v4'),
        region_name='auto',
    )

def autorizar_subida_foto(user_id: str, content_type: str, size_byte: int) -> dict:
    if content_type not in ALLOWED_MIME_TYPES:
        raise ValueError("Formato no permitido. Usa JPG, PNG o WebP.")
    if not (0<int(size_byte) <= MAX_PHOTO_BYTES):
        raise ValueError("El archivo debe pesar entre 1 byte y 5MB.")

    ext = ALLOWED_MIME_TYPES[content_type]
    storage_key = f"articulos/{user_id}/{uuid.uuid4().hex}.{ext}"

    client = _get_s3_client()
    upload_url = client.generate_presigned_url(
        ClientMethod='put_object',
        Params={
            'Bucket': settings.R2_BUCKET_NAME,
            'KEY': storage_key,
            'Content_type': content_type,
        },
        ExpiresIn=300, # 5minutos para completar la subida
    )

    return {
        'storage_key': storage_key,
        'upload_url': upload_url,
        'public_url': obtener_url_lectura(storage_key),
    }



def obtener_url_lectura(storage_key: str) -> str:
    if not storage_key:
        return "https://via.placeholder.com/400x400?text=Sin+Imagen"
    if storage_key.startswith(('http://', 'https://', 'data:', '/static/')):
        return storage_key
    base = settings.R2_PUBLIC_BASE_URL
    return f"{base}/{storage_key.lstrip('/')}" if base else storage_key


def eliminar_objeto_storage(storage_key: str) -> None:
    if not storage_key or storage_key.startswith(('http://', 'https://', 'data:', '/static/')):
        return
    client = _get_s3_client()
    client.delete_object(Bucket=settings.R2_BUCKET_NAME, Key=storage_key)
