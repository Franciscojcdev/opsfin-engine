"""
Block 2 - the client's categorization playbook (the knowledge that grounds the RAG).

These rules are what get embedded into Pinecone. When a record needs categorizing, we
retrieve the most relevant rules and ask the model to choose a category grounded in them,
instead of guessing from general knowledge. This is the whole point of the RAG: decisions
are anchored in THIS client's chart of accounts, not the model's priors.

Written in Spanish because the records are Spanish. Edit these to change how the system
categorizes, without touching any code. That separation (rules as data, not code) is a
talking point: an ops person can maintain the playbook without a developer.
"""

RULES = [
    {"id": "rule-inc-rent", "code": "INC-RENT",
     "text": "Ingreso por alquiler mensual recibido de un inquilino, es decir el cobro del canon "
             "locativo. Es un INGRESO, no un gasto. Senales tipicas: transferencia recibida o pago "
             "en efectivo cuyo concepto menciona alquiler, alq, renta, o el apellido del inquilino, "
             "por el monto del alquiler mensual. Ejemplos de concepto: 'TRANSF PEREZ ALQ MARZO DTO', "
             "'PAGO ALQUILER MAYO GOMEZ', 'efectivo alq abril luna', 'transferencia recibida ref 4471'."},
    {"id": "rule-inc-comm", "code": "INC-COMM",
     "text": "Ingreso por comision de la inmobiliaria. Retencion o cobro por la administracion del "
             "contrato, honorarios de gestion, porcentaje sobre el alquiler cobrado."},
    {"id": "rule-exp-maint", "code": "EXP-MAINT",
     "text": "Gasto de mantenimiento y reparaciones del inmueble. Plomeria, reparacion de canerias, "
             "electricidad, arreglos, pintura, mantenimiento de ascensores, service tecnico, obra."},
    {"id": "rule-exp-util", "code": "EXP-UTIL",
     "text": "Gasto de servicios publicos del inmueble. Agua, luz, electricidad, gas, y expensas "
             "correspondientes a servicios basicos del edificio."},
    {"id": "rule-exp-serv", "code": "EXP-SERV",
     "text": "Gasto de servicios contratados de forma recurrente. Limpieza, seguridad, vigilancia, "
             "porteria, abonos mensuales de servicios prestados por terceros."},
    {"id": "rule-exp-tax", "code": "EXP-TAX",
     "text": "Impuestos, tasas y sellados. ABL, impuesto inmobiliario o municipal, tasas de "
             "servicios, sellado de contratos, cargas fiscales."},
]

VALID_CODES = [r["code"] for r in RULES]
