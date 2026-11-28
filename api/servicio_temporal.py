"""Centinela de la Papa - Fase 3: rama temporal servida por API REST.

La GRU de la Fase 2 (pronóstico de periodo Hutton a 3 días) no se lleva a la
tablet: la exportación de capas recurrentes a LiteRT es poco fiable. Se sirve
en la nube y la tablet la consulta cuando hay señal.

Uso local:
    pip install -r requirements.txt
    uvicorn servicio_temporal:app --host 0.0.0.0 --port 8000

Archivos que necesita en la misma carpeta (los genera el cuaderno 03):
    gru_hutton.pth       pesos de la GRU (Release datos-fase2)
    escalador_gru.json   medias, desviaciones, orden de variables y umbral
"""
import json
import math
from datetime import date
from pathlib import Path
from typing import List

import torch
import torch.nn as nn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

CARPETA = Path(__file__).resolve().parent
CFG = json.loads((CARPETA / "escalador_gru.json").read_text(encoding="utf-8"))
VARS = CFG["variables"]                    # 8 variables diarias + sen_doy + cos_doy
VENTANA = CFG["ventana"]                   # 14 días


class Recurrente(nn.Module):
    """Misma arquitectura de la Fase 2 (celda GRU, estado oculto 64, salida logit)."""

    def __init__(self, n_feat=len(VARS), oculta=64):
        super().__init__()
        self.rec = nn.GRU(n_feat, oculta, batch_first=True)
        self.cabeza = nn.Linear(oculta, 1)

    def forward(self, x):
        salida, _ = self.rec(x)
        return self.cabeza(salida[:, -1, :])


MODELO = Recurrente()
MODELO.load_state_dict(torch.load(CARPETA / "gru_hutton.pth", map_location="cpu", weights_only=True))
MODELO.eval()


class Dia(BaseModel):
    fecha: date
    t_media: float
    t_min: float
    t_max: float
    hr_media: float = Field(ge=0, le=100)
    hr_max: float = Field(ge=0, le=100)
    horas_hr90: float = Field(ge=0, le=24)
    lluvia_mm: float = Field(ge=0)
    viento_ms: float = Field(ge=0)


class Consulta(BaseModel):
    dias: List[Dia] = Field(min_length=VENTANA, max_length=VENTANA,
                            description=f"Exactamente {VENTANA} días consecutivos, del más antiguo al más reciente")


app = FastAPI(title="Centinela de la Papa - riesgo climático de tizón tardío", version=CFG["version"])


@app.get("/salud")
def salud():
    return {"estado": "ok", "modelo": "GRU Hutton 3 días", "version": CFG["version"], "ventana_dias": VENTANA}


@app.post("/riesgo")
def riesgo(c: Consulta):
    fechas = [d.fecha for d in c.dias]
    if any((b - a).days != 1 for a, b in zip(fechas, fechas[1:])):
        raise HTTPException(422, "Los días deben ser consecutivos y estar en orden.")
    filas = []
    for d in c.dias:
        doy = d.fecha.timetuple().tm_yday
        v = d.model_dump()
        v["sen_doy"], v["cos_doy"] = math.sin(2 * math.pi * doy / 365.25), math.cos(2 * math.pi * doy / 365.25)
        filas.append([(v[k] - m) / s for k, m, s in zip(VARS, CFG["media"], CFG["desv"])])
    with torch.no_grad():
        p = torch.sigmoid(MODELO(torch.tensor([filas], dtype=torch.float32))).item()
    return {
        "fecha_corte": str(fechas[-1]),
        "probabilidad_hutton_3d": round(p, 4),
        "alerta": p >= CFG["umbral"],
        "umbral": CFG["umbral"],
        "mensaje": ("Riesgo de tizón tardío en los próximos 3 días: priorizar visitas."
                    if p >= CFG["umbral"] else "Sin riesgo climático alto en los próximos 3 días."),
        "nota": "Apoyo a la decisión. La decisión final la toma el técnico.",
    }
