"""Mega Módulo de Consultas (tanda 50, etapa 1) — 100 % lectura.

Toda consulta = Fuente -> Filtros -> Orden -> Agrupación -> Columnas -> Salida.
`motor.py` define la forma común; cada consulta vive en su propio módulo y se registra.
"""
from app.services.consultas.motor import REGISTRO, obtener, ejecutar, opciones  # noqa: F401
from app.services.consultas import deudores_concepto  # noqa: F401  (registra la consulta)
