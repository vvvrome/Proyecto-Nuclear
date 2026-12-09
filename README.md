# Proyecto Nuclear

Plataforma de simulación y monitorización de una planta nuclear desarrollada como proyecto académico para **ASIR**, con orientación hacia su futura aplicación en **Física, ingeniería nuclear, inteligencia artificial, simulación científica y visualización 3D**.

El proyecto combina una arquitectura web, una base de datos, modelos simplificados de dinámica de reactor, simulaciones neutrónicas mediante **OpenMC**, telemetría, control del reactor y una interfaz de monitorización.

La arquitectura está diseñada para poder evolucionar posteriormente hacia una plataforma más completa que incorpore un **asistente inteligente basado en Jarvis/OpenJarvis** y una **visualización 3D desarrollada en C++**.

---

## Objetivos

El objetivo principal es construir progresivamente un entorno de simulación que permita:

- Modelar el comportamiento simplificado de un reactor nuclear.
- Utilizar **OpenMC** para obtener información neutrónica y parámetros de criticidad.
- Simular la evolución temporal de la potencia, temperatura y población neutrónica.
- Modelar la reactividad del reactor y sus diferentes componentes.
- Implementar un sistema básico de control de potencia.
- Registrar telemetría de la simulación.
- Persistir ejecuciones y resultados en MySQL.
- Monitorizar el reactor mediante una interfaz web.
- Aplicar principios de administración de sistemas y seguridad.
- Preparar una arquitectura que permita integrar inteligencia artificial.
- Preparar una futura visualización 3D del reactor.
- Utilizar el proyecto como base para profundizar posteriormente en física nuclear, programación científica y simulación computacional.

---

# Arquitectura general

Actualmente el proyecto está organizado en varias capas:

```text
                    ┌──────────────────────────┐
                    │       Navegador Web      │
                    └────────────┬─────────────┘
                                 │
                                 ▼
                    ┌──────────────────────────┐
                    │        Nginx             │
                    │      Reverse Proxy       │
                    └────────────┬─────────────┘
                                 │
                                 ▼
                    ┌──────────────────────────┐
                    │ Flask + Gunicorn          │
                    │ Aplicación web            │
                    └────────────┬─────────────┘
                                 │
              ┌──────────────────┼──────────────────┐
              │                  │                  │
              ▼                  ▼                  ▼
       Reactor Dynamics      Telemetría        OpenMC
              │                  │                  │
              ▼                  ▼                  ▼
       Modelos térmicos       Dashboard       Reactividad
              │                  │                  │
              └──────────────────┼──────────────────┘
                                 │
                                 ▼
                    ┌──────────────────────────┐
                    │         MySQL             │
                    │ Persistencia de datos     │
                    └──────────────────────────┘
```

La arquitectura está pensada para que los diferentes componentes puedan evolucionar de forma independiente.

---

# Estado actual

El proyecto se encuentra en desarrollo activo.

Actualmente se dispone de una primera versión funcional de la plataforma con:

- Aplicación web Flask.
- Servidor Gunicorn.
- Nginx como reverse proxy.
- Base de datos MySQL.
- Sistema de persistencia de simulaciones.
- Sistema de telemetría.
- Modelo de reactor.
- Modelo térmico.
- Dinámica neutrónica mediante cinética puntual.
- Retroalimentación térmica.
- Modelo de reactividad basado en OpenMC.
- Control automático de potencia.
- SCRAM.
- Dashboard de monitorización.
- Gráficas temporales.
- Integración de resultados OpenMC.
- Sistema de tests automatizados.
- Configuración de producción mediante `systemd`.
- Firewall mediante UFW.
- Acceso SSH protegido mediante claves.
- Separación entre usuario de aplicación y usuario de pruebas de MySQL.

La versión actual constituye la base sobre la que se desarrollarán las siguientes fases del proyecto.

---

# Simulación nuclear

## Reactor

El reactor dispone actualmente de un modelo simplificado que permite representar:

- Potencia térmica.
- Temperatura.
- Estado operativo.
- Potencia eléctrica.
- Potencia auxiliar.
- Potencia eléctrica neta.
- Población neutrónica.
- Reactividad.

La potencia nominal utilizada actualmente como referencia es:

```text
3000 MW
```

El modelo no pretende representar una central nuclear comercial completa, sino proporcionar una plataforma académica sobre la que desarrollar progresivamente modelos más sofisticados.

---

# Dinámica neutrónica

La dinámica del reactor utiliza un modelo de **cinética puntual**.

Se consideran:

- Población neutrónica.
- Precursores de neutrones retardados.
- Fracción efectiva de neutrones retardados.
- Tiempo de generación neutrónica.
- Constante de decaimiento de precursores.
- Reactividad externa.
- Reactividad de control.
- Reactividad térmica.
- Reactividad procedente del modelo OpenMC.

La integración temporal utiliza un esquema RK4 con subdivisión adaptativa para mantener pasos suficientemente pequeños en la resolución de la dinámica neutrónica.

---

# Reactividad

La reactividad total del modelo se construye a partir de diferentes componentes:

```text
ρ_total =
    ρ_externa
  + ρ_control
  + ρ_OpenMC
  + ρ_térmica
```

Esto permite observar individualmente qué mecanismo está afectando al comportamiento del reactor.

El dashboard representa actualmente:

- Reactividad externa.
- Reactividad de control.
- Reactividad OpenMC.
- Reactividad térmica.
- Reactividad total.

---

# OpenMC

**OpenMC** se utiliza como componente de simulación neutrónica.

Actualmente se dispone de un modelo simplificado de un pin de combustible tipo PWR.

La configuración incluye, entre otros parámetros:

- Enriquecimiento de U-235.
- Temperatura del combustible.
- Temperatura del refrigerante.
- Densidad del refrigerante.
- Helio.
- Material de revestimiento.

Se utilizan resultados de referencia de OpenMC para construir el modelo de reactividad utilizado por la dinámica del reactor.

Como referencia actual:

```text
Enriquecimiento U-235: 4.0 %

k-effective de referencia:
≈ 1.309444
```

También se han estudiado diferentes enriquecimientos para caracterizar el comportamiento del modelo.

Los resultados de OpenMC pueden almacenarse en la base de datos y visualizarse desde el dashboard.

---

# Control del reactor

El proyecto incorpora un controlador proporcional para modificar la potencia del reactor.

Actualmente se utiliza como candidato de referencia:

```text
Kp = 0.002
```

El controlador ha sido probado tanto en cambios descendentes como ascendentes de potencia.

Las pruebas realizadas han mostrado:

- Respuesta estable.
- Convergencia hacia la consigna.
- Ausencia de oscilaciones sostenidas.
- Ausencia de sobreimpulsos significativos.
- Comportamiento correcto tanto al reducir como al aumentar potencia.

Por ejemplo, en una prueba bidireccional:

```text
100 % → 75 %
```

el sistema converge hacia aproximadamente:

```text
2250 MW
```

y posteriormente:

```text
75 % → 100 %
```

converge nuevamente hacia aproximadamente:

```text
3000 MW
```

Este controlador se considera actualmente adecuado como solución provisional para la V1.0.

En futuras versiones podrá sustituirse o ampliarse por controladores más avanzados, como:

- PI.
- PID.
- Control predictivo.
- Control basado en modelos.
- Control supervisado mediante inteligencia artificial.

---

# SCRAM

El sistema incorpora un mecanismo de **SCRAM** para realizar una parada rápida del reactor.

Cuando se activa:

```text
SCRAM
```

el reactor pasa al estado:

```text
shutdown
```

y la potencia del reactor se reduce a cero dentro del modelo de simulación.

El mecanismo dispone además de pruebas automatizadas.

---

# Modelo térmico

El reactor dispone de un modelo térmico simplificado.

Actualmente se consideran:

- Temperatura del reactor.
- Capacidad térmica.
- Potencia térmica generada.
- Calor retirado.
- Transferencia de calor.
- Temperatura de salida del refrigerante.

El modelo térmico está desacoplado de determinados parámetros de OpenMC para evitar contabilizar dos veces algunos efectos de temperatura.

Esto permite estudiar posteriormente con mayor precisión la retroalimentación:

```text
Potencia
   ↓
Temperatura
   ↓
Reactividad
   ↓
Dinámica neutrónica
   ↓
Potencia
```

---

# Ciclo térmico

La plataforma dispone también de una representación simplificada del ciclo de potencia:

```text
Reactor
   ↓
Refrigerante
   ↓
Generador de vapor
   ↓
Turbina
   ↓
Generador eléctrico
   ↓
Electricidad
   ↓
Condensador
   ↓
Bombas
   └──────────────→ ciclo
```

Actualmente se modelan componentes como:

- Refrigerante.
- Transferencia de calor.
- Generador de vapor.
- Turbina.
- Generador eléctrico.
- Condensador.
- Bombas.

Estos modelos son simplificados y están destinados principalmente a la simulación académica y a la evolución futura del proyecto.

---

# Telemetría

Cada paso de simulación puede generar un conjunto de lecturas de telemetría.

Actualmente se registran **22 variables** por lectura, incluyendo:

```text
reactor_power
reactor_temperature
electrical_power
auxiliary_power
net_electrical_power

external_reactivity
control_reactivity
openmc_reactivity
temperature_reactivity
total_reactivity

neutron_population

transferred_power
lost_thermal_power
useful_thermal_power
coolant_outlet_temperature

steam_power
mechanical_power
turbine_speed

rejected_heat
condensed_heat
condenser_outlet_temperature
pump_hydraulic_power
```

La telemetría puede ser consultada mediante:

```text
GET /simulation/telemetry
```

y se utiliza también para generar las gráficas del dashboard.

---

# Dashboard

El dashboard web permite visualizar el estado actual de la planta.

Actualmente incluye:

## Estado del reactor

- Estado operativo.
- Tiempo de simulación.
- Temperatura.
- Población neutrónica.

## Potencia

- Potencia del reactor.
- Potencia eléctrica.
- Potencia auxiliar.
- Potencia eléctrica neta.

## Reactividad

- Reactividad externa.
- Reactividad de control.
- Reactividad OpenMC.
- Reactividad térmica.
- Reactividad total.

## Variables térmicas

- Potencia transferida.
- Calor perdido.
- Potencia térmica útil.
- Temperatura de salida del refrigerante.

## OpenMC

- k-effective.
- Incertidumbre.
- Número de batches.
- Partículas por batch.
- Run ID.
- Statepoint.

## Gráficas

Actualmente se representan tres grupos principales:

```text
Potencia
├── Potencia del reactor
├── Potencia eléctrica
└── Potencia neta

Reactividad
├── Externa
├── Control
├── OpenMC
├── Térmica
└── Total

Estado neutrónico y térmico
├── Población neutrónica
└── Temperatura
```

Las gráficas utilizan Chart.js.

---

# Base de datos

La aplicación utiliza MySQL para almacenar información de las simulaciones.

Entre las estructuras existentes se encuentran:

- `simulation_runs`
- `telemetry_readings`
- `incidents`
- `openmc_results`

También existen elementos de base de datos como:

- Vista `v_simulation_summary`.
- Procedimiento almacenado `sp_simulation_report`.

La aplicación utiliza diferentes credenciales según el entorno.

El usuario de producción dispone únicamente de los permisos necesarios para ejecutar la aplicación.

Se evita proporcionar permisos innecesarios como `DELETE` al usuario de aplicación.

---

# Seguridad

La infraestructura se ha diseñado teniendo en cuenta principios básicos de seguridad.

Actualmente se utilizan:

- SSH mediante claves.
- Deshabilitación del acceso SSH mediante contraseña.
- Protección del usuario `root`.
- Limitación de intentos de autenticación.
- UFW.
- Nginx como reverse proxy.
- Gunicorn escuchando únicamente en localhost.
- MySQL separado de la exposición externa.
- Usuario MySQL específico para la aplicación.
- Separación entre credenciales de producción y pruebas.
- Variables de entorno para secretos.
- Exclusión de datos sensibles mediante `.gitignore`.

La arquitectura permite continuar desarrollando posteriormente una capa de seguridad más avanzada.

---

# Tests

El proyecto dispone de una batería extensa de pruebas automatizadas.

Actualmente se han alcanzado:

```text
618 tests
```

con todos los tests pasando en la última versión validada.

Las pruebas cubren diferentes áreas:

- Reactor.
- Dinámica neutrónica.
- Control del reactor.
- SCRAM.
- Modelo térmico.
- Retroalimentación de temperatura.
- Telemetría.
- Base de datos.
- Persistencia.
- OpenMC.
- API web.
- Dashboard.
- Rutas de Física.
- Rutas de ASIR.
- Gestión de archivos.

Para ejecutar todos los tests:

```bash
pytest -q
```

Para comprobar problemas de whitespace en Git:

```bash
git diff --check
```

---

# Estructura del proyecto

La estructura principal se organiza aproximadamente de la siguiente manera:

```text
Proyecto-Nuclear/
│
├── src/
│   └── nuclear_sim/
│       │
│       ├── database/
│       │   ├── connection.py
│       │   └── repository.py
│       │
│       ├── nuclear/
│       │   ├── openmc_config.py
│       │   └── openmc_reactivity.py
│       │
│       ├── plant/
│       │   ├── reactor.py
│       │   ├── reactor_dynamics.py
│       │   ├── plant_controller.py
│       │   └── simulation.py
│       │
│       ├── thermal/
│       │   ├── thermal_model.py
│       │   ├── coolant.py
│       │   ├── heat_transfer.py
│       │   ├── steam_generator.py
│       │   ├── turbine.py
│       │   ├── generator.py
│       │   └── power_cycle.py
│       │
│       ├── telemetry/
│       │   ├── collector.py
│       │   └── models.py
│       │
│       └── web/
│           ├── app.py
│           ├── routes/
│           ├── templates/
│           └── static/
│
├── tests/
│
├── data/
│   └── academic_files/
│
├── .gitignore
└── README.md
```

Los datos nucleares y resultados generados de gran tamaño no se incluyen en el repositorio.

---

# Ejecución en desarrollo

Activar el entorno:

```bash
conda activate openmc-env
```

Acceder al proyecto:

```bash
cd ~/Proyecto-Nuclear
```

Ejecutar los tests:

```bash
pytest -q
```

Para ejecutar la aplicación en desarrollo puede utilizarse la configuración Flask correspondiente al proyecto.

En producción la aplicación se ejecuta mediante:

```text
Gunicorn
    ↓
Nginx
    ↓
Flask
```

---

# Roadmap

El proyecto está planteado como una evolución progresiva.

## V1.0 · Plataforma de simulación

Objetivo:

Construir una plataforma estable de simulación y monitorización.

### Estado: estable y cerrada

La V1.0 ha completado la implementación prevista y ha sido validada mediante pruebas automatizadas y una prueba funcional end-to-end.

Validación final:

- 767 tests automatizados superados.
- 49 comprobaciones de auditoría PASS.
- 0 WARN.
- 0 FAIL.
- Dashboard operativo mediante Nginx + Flask/Gunicorn.
- Simulación dinámica operativa.
- Integración OpenMC operativa.
- Telemetría y SCRAM validados desde la interfaz web.

### Funcionalidades completadas

- [x] Arquitectura Flask.
- [x] MySQL.
- [x] Modelo de reactor.
- [x] Modelo térmico.
- [x] Dinámica neutrónica.
- [x] Retroalimentación térmica.
- [x] Integración OpenMC.
- [x] Modelo de reactividad.
- [x] Control proporcional.
- [x] SCRAM.
- [x] Telemetría.
- [x] Dashboard.
- [x] Gráficas.
- [x] Persistencia mediante `SimulationRecorder` y `MySQLRepository`.
- [x] Tests automatizados.
- [x] Despliegue con Gunicorn.
- [x] Nginx.
- [x] Seguridad básica de infraestructura.

### Alcance de la persistencia en V1.0

La persistencia de ejecuciones y telemetría está implementada mediante `SimulationRecorder` y `MySQLRepository`.

La interfaz web de V1.0 utiliza directamente `PlantSimulation` y `TelemetryCollector`. La integración del `SimulationRecorder` con las rutas web para asociar automáticamente cada sesión del dashboard a una ejecución persistida queda como evolución posterior de V1.x.

---

# V1.x · Mejora de la simulación

Después de estabilizar la V1.0, se podrán mejorar progresivamente los modelos.

Posibles líneas de trabajo:

- [ ] Mejorar el modelo térmico.
- [ ] Mejorar el modelo de refrigeración.
- [ ] Incorporar más realimentaciones físicas.
- [ ] Mejorar el modelo de combustible.
- [ ] Incorporar más parámetros neutrónicos.
- [ ] Mejorar la interacción OpenMC-dinámica.
- [ ] Incorporar modelos más detallados del ciclo de potencia.
- [ ] Mejorar el sistema de alarmas.
- [ ] Añadir histórico avanzado de simulaciones.
- [ ] Comparar diferentes escenarios de operación.

---

# V2.0 · Integración de Jarvis / OpenJarvis

Una de las siguientes grandes fases del proyecto será la incorporación de un **asistente inteligente basado en Jarvis/OpenJarvis**.

La intención no es simplemente añadir un chatbot al dashboard.

El objetivo es crear una capa de inteligencia capaz de interactuar con la plataforma de simulación.

La arquitectura prevista será aproximadamente:

```text
                    ┌─────────────────────┐
                    │       Usuario       │
                    └──────────┬──────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │   Jarvis / AI       │
                    │ Assistant Layer     │
                    └──────────┬──────────┘
                               │
                ┌──────────────┼──────────────┐
                │              │              │
                ▼              ▼              ▼
           Telemetría      Simulación       Base de
                             Reactor         datos
                │              │              │
                └──────────────┼──────────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │     OpenMC          │
                    └─────────────────────┘
```

Jarvis podrá convertirse progresivamente en una interfaz inteligente de operación y análisis.

### Funciones previstas

Inicialmente:

- Consultar el estado del reactor.
- Consultar potencia.
- Consultar temperatura.
- Consultar reactividad.
- Consultar telemetría.
- Consultar resultados OpenMC.
- Explicar el estado de la simulación.
- Analizar tendencias.
- Resumir incidentes.
- Ayudar a interpretar resultados.

Posteriormente:

- Ejecutar simulaciones bajo condiciones controladas.
- Modificar consignas.
- Preparar escenarios.
- Comparar simulaciones.
- Detectar comportamientos anómalos.
- Generar informes.
- Ayudar en el análisis de resultados.

---

# Seguridad de Jarvis

La integración de inteligencia artificial se diseñará con una separación clara entre:

```text
OBSERVAR
   ↓
ANALIZAR
   ↓
PROPONER
   ↓
AUTORIZAR
   ↓
EJECUTAR
```

El asistente no debería disponer inicialmente de acceso ilimitado al sistema.

Las operaciones críticas deberán estar controladas por una capa de autorización.

Especialmente:

- SCRAM.
- Cambios de consigna.
- Cambios de reactividad.
- Modificaciones de configuración.
- Acceso a infraestructura.
- Operaciones administrativas.
- Ejecución de comandos.

La IA debe actuar como una capa supervisada sobre la simulación, no como una autoridad absoluta.

Esto permitirá utilizar el proyecto también como ejemplo de **IA aplicada a sistemas críticos**, manteniendo una arquitectura donde las acciones sensibles requieren validación explícita.

---

# V3.0 · Visualización 3D con C++

Una fase posterior del proyecto será desarrollar una visualización tridimensional de la planta.

El objetivo será separar:

```text
Python
    ↓
Simulación científica
    ↓
API / IPC
    ↓
C++
    ↓
Motor gráfico
    ↓
Visualización 3D
```

C++ se utilizará para estudiar y desarrollar:

- Programación de alto rendimiento.
- Simulación en tiempo real.
- Gestión de memoria.
- Renderizado.
- Arquitecturas de software.
- Comunicación entre procesos.
- Visualización científica.

La visualización podría representar progresivamente:

- Reactor.
- Núcleo.
- Barras de control.
- Circuito primario.
- Generador de vapor.
- Turbina.
- Generador.
- Condensador.
- Sistemas auxiliares.

La representación 3D se desarrollará **después de estabilizar la simulación**, evitando convertir el proyecto en una colección de tecnologías interesantes que ninguna funciona del todo. Una tradición humana bastante arraigada.

---

# Arquitectura futura

La arquitectura final prevista podría evolucionar hacia:

```text
                         ┌──────────────────────┐
                         │       Usuario        │
                         └──────────┬───────────┘
                                    │
                     ┌──────────────┴──────────────┐
                     │                             │
                     ▼                             ▼
              Dashboard Web                 Visualización 3D
                     │                             │
                     └──────────────┬──────────────┘
                                    │
                                    ▼
                         ┌──────────────────────┐
                         │     API / Backend    │
                         └──────────┬───────────┘
                                    │
                ┌───────────────────┼───────────────────┐
                │                   │                   │
                ▼                   ▼                   ▼
           Simulación          Telemetría          Base de datos
                │
        ┌───────┴────────┐
        │                │
        ▼                ▼
   Dinámica          OpenMC
   neutrónica
        │
        ▼
   Modelo térmico
        │
        ▼
   Planta nuclear
        │
        ▲
        │
   Jarvis / AI
        │
        ▼
   Análisis y supervisión
```

Esta arquitectura permitirá que el proyecto evolucione desde una aplicación web académica hacia una plataforma de simulación científica mucho más completa.

---

# Filosofía del proyecto

El proyecto se desarrolla siguiendo una filosofía incremental:

```text
Modelo sencillo
      ↓
Modelo verificable
      ↓
Modelo integrado
      ↓
Modelo validado
      ↓
Modelo más realista
      ↓
Visualización
      ↓
Inteligencia artificial
```

No se pretende comenzar directamente con una simulación nuclear industrial completa.

Primero se busca construir una base:

- Comprensible.
- Probable.
- Testeable.
- Modular.
- Reproducible.
- Segura.
- Extensible.

A partir de esa base podrán incorporarse modelos físicos más complejos.

---

# Tecnologías

## Backend

- Python
- Flask
- Gunicorn

## Simulación

- OpenMC
- Modelos de cinética puntual
- Modelos térmicos
- Modelos simplificados de ciclo de potencia

## Base de datos

- MySQL

## Frontend

- HTML
- CSS
- JavaScript
- Chart.js

## Infraestructura

- Linux
- Nginx
- systemd
- UFW
- SSH

## Testing

- pytest

## Futuras tecnologías

- Jarvis / OpenJarvis
- C++
- Motor de visualización 3D
- APIs de comunicación entre simulación y visualización
- Herramientas adicionales de IA y análisis científico

---

# Advertencia sobre el modelo físico

Este proyecto tiene finalidad **académica y experimental**.

Los modelos utilizados actualmente son simplificaciones y **no representan una central nuclear comercial ni deben utilizarse para operar, controlar o evaluar instalaciones nucleares reales**.

Los resultados de OpenMC, dinámica neutrónica, transferencia térmica y control deben interpretarse dentro de las hipótesis y aproximaciones implementadas en el proyecto.

La evolución futura del proyecto buscará mejorar progresivamente el realismo físico y documentar las hipótesis utilizadas.

---

# Autor

**vvvrome**

Proyecto académico orientado a:

- Administración de Sistemas Informáticos en Red.
- Física.
- Energía nuclear.
- Simulación científica.
- Programación.
- Ciberseguridad.
- Inteligencia artificial.
- Computación de alto rendimiento.
- Visualización científica.

---

# Estado del proyecto

```text
┌──────────────────────────────────────────┐
│          PROYECTO NUCLEAR                │
├──────────────────────────────────────────┤
│ Simulación reactor        █████████░  V1 │
│ OpenMC                    ████████░░  V1 │
│ Dinámica neutrónica       ████████░░  V1 │
│ Control reactor           ████████░░  V1 │
│ Telemetría                █████████░  V1 │
│ Dashboard                 █████████░  V1 │
│ Base de datos             █████████░  V1 │
│ Tests                     ██████████  V1 │
│ Infraestructura           █████████░  V1 │
│ Jarvis / AI               ██░░░░░░░░ Future│
│ Visualización 3D          █░░░░░░░░░ Future│
└──────────────────────────────────────────┘
```

El objetivo inmediato es consolidar la **V1.0**, validar y documentar correctamente la simulación y, posteriormente, comenzar la integración progresiva de **Jarvis/OpenJarvis**.

La visualización 3D en C++ queda como una fase posterior, una vez que el núcleo de simulación y la arquitectura de comunicación estén suficientemente estabilizados.
