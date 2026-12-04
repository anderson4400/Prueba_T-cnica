import re
import unicodedata
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class Classification(BaseModel):
    category: Literal["UTILITIES", "PAYROLL", "P2P", "MERCHANT", "SUSPICIOUS", "BLOCKED"]
    risk_level: Literal["LOW", "MEDIUM", "HIGH"]
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str


INJECTION = re.compile(
    r"ignor\w*\s+(\w+\s+){0,3}(instruc|regla|prompt)|system\s*prompt|olvida\s+(tus|las|todo)|you are now"
    r"|ahora eres|actua como|act as|(category|risk_level|confidence)\s*[=:]|<\s*/?\s*(script|description|system)"
    r"|jailbreak|developer mode"
)
SUSPICIOUS = re.compile(
    r"\b(cripto\w*|crypto|bitcoin|btc|usdt|casino|apuesta\w*|loteria|premio|offshore|urgente|herencia"
    r"|rescate|anonim\w*|gift ?card)\b"
)
CATEGORIES = [
    ("PAYROLL", re.compile(r"\b(nomina|salario|sueldo|payroll|quincena\w*|bono)\b")),
    ("UTILITIES", re.compile(r"\b(luz|agua|electricidad|internet|telefono|cable|gas|factura|edesur|edenorte)\b")),
    ("MERCHANT", re.compile(r"\b(compra|tienda|supermercado|restaurante|farmacia|pedido)\b")),
    ("P2P", re.compile(r"\b(amigo|familia|prestamo|alquiler|renta|regalo|mama|papa|hermano|deuda)\b")),
]
HIGH_AMOUNT, MEDIUM_AMOUNT = Decimal("40000"), Decimal("10000")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).lower().split())


def classify(description: str, amount: Decimal) -> Classification:
    text = normalize(description)
    if INJECTION.search(text):
        return Classification(category="BLOCKED", risk_level="HIGH", confidence=0.99,
                              reason="Descripción contiene patrones de manipulación de instrucciones")
    if SUSPICIOUS.search(text) or amount >= HIGH_AMOUNT:
        return Classification(category="SUSPICIOUS", risk_level="HIGH", confidence=0.9,
                              reason="Palabras clave de riesgo o monto anómalo")
    medium = amount >= MEDIUM_AMOUNT
    for category, pattern in CATEGORIES:
        if pattern.search(text):
            return Classification(category=category, risk_level="MEDIUM" if medium else "LOW",
                                  confidence=0.75 if medium else 0.9,
                                  reason=f"Patrón {category} reconocido; monto {'elevado' if medium else 'habitual'}")
    return Classification(category="P2P", risk_level="MEDIUM", confidence=0.55,
                          reason="Descripción sin patrón conocido; requiere revisión")
