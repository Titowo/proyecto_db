import json
from datetime import datetime
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from bson import ObjectId
from bson.errors import InvalidId
from .models import Articulo, ArticuloSQL, CategoriaRef, VendedorRef, FotoArticulo
from .decorators import requiere_jwt
from .storage_r2 import obtener_url_lectura, eliminar_objeto_storage


def crear_respuesta_error(codigo, mensaje, detalles=None, status=400):
    error_data = {"codigo": codigo, "mensaje": mensaje}
    if detalles:
        error_data["detalles"] = detalles
    return JsonResponse({"success": False, "error": error_data}, status=status)


def _serializar_articulo_mongo(art):
    foto_principal = next((f.url_resuelta for f in art.fotos if f.es_principal), None)
    if not foto_principal and art.fotos:
        foto_principal = art.fotos[0].url_resuelta
    return {
        "id_articulo": str(art.id),
        "nombre": art.nombre,
        "descripcion": art.descripcion,
        "precio": int(float(art.precio or 0)),
        "stock": int(float(art.stock or 0)),
        "talla": art.talla,
        "marca": art.marca,
        "categoria": art.categoria.nombre if art.categoria else "",
        "estado_conservacion": art.estado_conservacion,
        "estado_publicacion": art.estado_publicacion,
        "foto_principal": foto_principal,
        "fotos": [{"storage_key": f.storage_key, "url": f.url_resuelta, "es_principal": f.es_principal} for f in art.fotos],
        "vendedor": {
            "id_usuario": art.vendedor.id_usuario if art.vendedor else "",
            "username": art.vendedor.nombre_usuario if art.vendedor else "Desconocido",
        }
    }


# ==============================================================================
# 1. API REST NoSQL (MongoDB) -> /api/v1/articulos/ y /api/v1/articulos/<id>/
# ==============================================================================
@csrf_exempt
def api_articulos_coleccion(request):
    if request.method == 'GET':
        query = {"estado_publicacion__ne": "Vendido"}
        if request.GET.get('categoria'):
            query["categoria__nombre__icontains"] = request.GET.get('categoria')
        if request.GET.get('marca'):
            query["marca__icontains"] = request.GET.get('marca')
        if request.GET.get('talla'):
            query["talla"] = request.GET.get('talla')

        try:
            precio_min = float(request.GET['precio_min']) if 'precio_min' in request.GET else None
            precio_max = float(request.GET['precio_max']) if 'precio_max' in request.GET else None
            page = max(1, int(request.GET.get('page', 1)))
            limit = min(max(1, int(request.GET.get('limit', 20))), 50)
        except ValueError:
            return crear_respuesta_error("DATOS_INVALIDOS", "Parámetros numéricos inválidos.", status=400)

        resultados = []
        for art in Articulo.objects(**query).order_by('-fecha_publicacion'):
            p = float(art.precio or 0)
            if precio_min is not None and p < precio_min:
                continue
            if precio_max is not None and p > precio_max:
                continue
            resultados.append(_serializar_articulo_mongo(art))

        total = len(resultados)
        inicio = (page - 1) * limit
        return JsonResponse({
            "success": True,
            "motor": "MongoDB (NoSQL)",
            "data": resultados[inicio:inicio + limit],
            "meta": {"page": page, "limit": limit, "total": total}
        }, status=200)

    if request.method == 'POST':
        return _crear_articulo_mongo(request)

    return crear_respuesta_error("METODO_NO_PERMITIDO", "Use GET o POST", status=405)


@requiere_jwt()
def _crear_articulo_mongo(request):
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return crear_respuesta_error("DATOS_INVALIDOS", "JSON malformado.", status=400)

    requeridos = ['nombre', 'descripcion', 'precio', 'stock', 'talla', 'marca', 'categoria', 'estado_conservacion']
    faltantes = [c for c in requeridos if c not in data or str(data[c]).strip() == '']
    if faltantes:
        return crear_respuesta_error("DATOS_INVALIDOS", "Faltan campos obligatorios.", {"faltan": faltantes}, status=400)

    try:
        precio = int(data['precio'])
        stock = int(data['stock'])
        if precio < 1 or stock < 1:
            raise ValueError
    except (ValueError, TypeError):
        return crear_respuesta_error("DATOS_INVALIDOS", "precio y stock deben ser enteros mayores a 0.", status=400)

    uid = request.jwt_payload.get('sub')
    fotos = []
    for idx, key in enumerate(data.get('storage_keys', [])):
        fotos.append(FotoArticulo(
            storage_key=key,
            url_imagen=obtener_url_lectura(key),
            es_principal=(idx == 0)
        ))

    art = Articulo(
        nombre=data['nombre'].strip(),
        descripcion=data['descripcion'].strip(),
        precio=str(precio),
        stock=str(stock),
        talla=data['talla'].strip(),
        marca=data['marca'].strip(),
        estado_conservacion=data['estado_conservacion'].strip(),
        estado_publicacion='Activo',
        fecha_publicacion=datetime.now().isoformat(timespec='seconds'),
        vendedor=VendedorRef(id_usuario=str(uid), nombre_usuario=data.get('username', '@vendedor')),
        categoria=CategoriaRef(id_categoria=str(ObjectId()), nombre=data['categoria'].strip()),
        fotos=fotos,
    ).save()

    return JsonResponse({"success": True, "motor": "MongoDB (NoSQL)", "data": _serializar_articulo_mongo(art)}, status=201)


@csrf_exempt
def api_articulo_detalle(request, id_articulo):
    try:
        oid = ObjectId(id_articulo)
    except InvalidId:
        return crear_respuesta_error("DATOS_INVALIDOS", "ID de artículo inválido.", status=400)

    art = Articulo.objects(id=oid).first()
    if not art:
        return crear_respuesta_error("NO_ENCONTRADO", "Artículo no encontrado en MongoDB.", status=404)

    if request.method == 'GET':
        return JsonResponse({"success": True, "motor": "MongoDB (NoSQL)", "data": _serializar_articulo_mongo(art)}, status=200)

    if request.method in ('PUT', 'PATCH'):
        return _actualizar_articulo_mongo(request, art)

    if request.method == 'DELETE':
        return _eliminar_articulo_mongo(request, art)

    return crear_respuesta_error("METODO_NO_PERMITIDO", "Use GET, PUT, PATCH o DELETE", status=405)


@requiere_jwt()
def _actualizar_articulo_mongo(request, art):
    uid = str(request.jwt_payload.get('sub'))
    if art.vendedor and str(art.vendedor.id_usuario) != uid:
        return crear_respuesta_error("SIN_PERMISO", "Solo el vendedor dueño puede editar este artículo.", status=403)

    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return crear_respuesta_error("DATOS_INVALIDOS", "JSON malformado.", status=400)

    if 'precio' in data:
        if int(data['precio']) < 1:
            return crear_respuesta_error("DATOS_INVALIDOS", "El precio debe ser mayor a 0.", status=400)
        art.precio = str(int(data['precio']))
    if 'stock' in data:
        if int(data['stock']) < 0:
            return crear_respuesta_error("DATOS_INVALIDOS", "El stock no puede ser negativo.", status=400)
        art.stock = str(int(data['stock']))
    for campo in ('nombre', 'descripcion', 'talla', 'marca', 'estado_conservacion', 'estado_publicacion'):
        if campo in data:
            setattr(art, campo, str(data[campo]).strip())

    art.save()
    return JsonResponse({"success": True, "motor": "MongoDB (NoSQL)", "data": _serializar_articulo_mongo(art)}, status=200)


@requiere_jwt()
def _eliminar_articulo_mongo(request, art):
    uid = str(request.jwt_payload.get('sub'))
    if art.vendedor and str(art.vendedor.id_usuario) != uid:
        return crear_respuesta_error("SIN_PERMISO", "Solo el vendedor dueño puede eliminar este artículo.", status=403)

    for foto in art.fotos:
        eliminar_objeto_storage(foto.storage_key)
    art.delete()
    return JsonResponse({"success": True, "motor": "MongoDB (NoSQL)", "message": "Artículo y fotos R2 eliminados"}, status=200)


# ==============================================================================
# 2. API REST SQL (PostgreSQL) -> /api/v1/sql/articulos/ y /api/v1/sql/articulos/<id>/
# ==============================================================================
def _serializar_sql(a):
    return {
        "id": a.id,
        "nombre": a.nombre,
        "descripcion": a.descripcion,
        "precio": a.precio,
        "stock": a.stock,
        "talla": a.talla,
        "marca": a.marca,
        "categoria": a.categoria,
        "estado_conservacion": a.estado_conservacion,
        "estado_publicacion": a.estado_publicacion,
        "vendedor_username": a.vendedor_username,
        "foto_principal_url": obtener_url_lectura(a.foto_principal_key),
    }


@csrf_exempt
def api_sql_articulos_coleccion(request):
    if request.method == 'GET':
        qs = ArticuloSQL.objects.all().order_by('-id')
        return JsonResponse({
            "success": True,
            "motor": "PostgreSQL (SQL)",
            "total": qs.count(),
            "data": [_serializar_sql(a) for a in qs]
        }, status=200)

    if request.method == 'POST':
        try:
            data = json.loads(request.body or '{}')
            requeridos = ['nombre', 'descripcion', 'precio', 'stock', 'talla', 'marca', 'categoria', 'estado_conservacion']
            faltantes = [c for c in requeridos if c not in data or str(data[c]).strip() == '']
            if faltantes:
                return crear_respuesta_error("DATOS_INVALIDOS", "Faltan campos obligatorios en SQL.", {"faltan": faltantes}, status=400)

            precio = int(data['precio'])
            stock = int(data['stock'])
            if precio < 1 or stock < 1:
                return crear_respuesta_error("DATOS_INVALIDOS", "precio y stock deben ser >= 1.", status=400)

            art = ArticuloSQL.objects.create(
                nombre=data['nombre'],
                descripcion=data['descripcion'],
                precio=precio,
                stock=stock,
                talla=data['talla'],
                marca=data['marca'],
                categoria=data['categoria'],
                estado_conservacion=data['estado_conservacion'],
                vendedor_username=data.get('vendedor_username', '@vendedor'),
                foto_principal_key=data.get('foto_principal_key', ''),
            )
            return JsonResponse({"success": True, "motor": "PostgreSQL (SQL)", "data": _serializar_sql(art)}, status=201)
        except (ValueError, TypeError, json.JSONDecodeError) as e:
            return crear_respuesta_error("DATOS_INVALIDOS", f"Datos inválidos: {e}", status=400)

    return crear_respuesta_error("METODO_NO_PERMITIDO", "Use GET o POST", status=405)


@csrf_exempt
def api_sql_articulo_detalle(request, id_sql):
    art = ArticuloSQL.objects.filter(id=id_sql).first()
    if not art:
        return crear_respuesta_error("NO_ENCONTRADO", f"Artículo id={id_sql} no existe en PostgreSQL.", status=404)

    if request.method == 'GET':
        return JsonResponse({"success": True, "motor": "PostgreSQL (SQL)", "data": _serializar_sql(art)}, status=200)

    if request.method in ('PUT', 'PATCH'):
        try:
            data = json.loads(request.body or '{}')
            if 'precio' in data:
                if int(data['precio']) < 1:
                    return crear_respuesta_error("DATOS_INVALIDOS", "El precio debe ser mayor a 0.", status=400)
                art.precio = int(data['precio'])
            if 'stock' in data:
                if int(data['stock']) < 0:
                    return crear_respuesta_error("DATOS_INVALIDOS", "El stock no puede ser negativo.", status=400)
                art.stock = int(data['stock'])
            for campo in ('nombre', 'descripcion', 'talla', 'marca', 'categoria', 'estado_conservacion', 'estado_publicacion'):
                if campo in data:
                    setattr(art, campo, data[campo])
            art.save()
            return JsonResponse({"success": True, "motor": "PostgreSQL (SQL)", "data": _serializar_sql(art)}, status=200)
        except (ValueError, TypeError, json.JSONDecodeError) as e:
            return crear_respuesta_error("DATOS_INVALIDOS", str(e), status=400)

    if request.method == 'DELETE':
        art.delete()
        return JsonResponse({"success": True, "motor": "PostgreSQL (SQL)", "message": f"Artículo id={id_sql} eliminado de PostgreSQL"}, status=200)

    return crear_respuesta_error("METODO_NO_PERMITIDO", "Use GET, PUT, PATCH o DELETE", status=405)
