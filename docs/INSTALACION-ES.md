# Broadcast Network Monitor · Guía de instalación

Esta guía empieza con un demo y termina con un monitor que se inicia automáticamente. Los comandos están pensados para **Raspberry Pi OS o Debian**. Puedes abrir el dashboard desde macOS o Windows. El proceso de monitoreo se ejecuta en la Raspberry Pi, la PC con Linux o una máquina virtual Linux.

## 1. Elige dónde instalarlo

Para empezar, conecta el monitor por Ethernet al **mismo segmento de administración** que los equipos que quieres supervisar. Por ejemplo, si un switch y un encoder tienen sus IP de administración en la VLAN 20, conecta el monitor a un puerto habilitado para esa VLAN y asigna al monitor una IP libre de ese segmento, con la máscara correcta. Pide al administrador la IP, máscara, gateway y VLAN si no los conoces.

El monitor también puede comprobar equipos en **otras subredes o VLAN** si hay rutas y reglas de firewall que permiten la ida y el regreso. No necesitas mezclar la red de administración con la red de video para hacerlo. La lista **Local neighbors** solo muestra vecinos IPv4 que Linux ya aprendió en sus enlaces locales. Un equipo en otra VLAN puede responder a una prueba y seguir ausente de esa lista.

Si ejecutas el monitor en una VM, revisa a qué red virtual está conectada. Una VM con NAT puede alcanzar equipos si el host lo permite, pero su tabla de vecinos normalmente refleja su red virtual. Para ver los vecinos de una VLAN concreta, conecta la VM a un puente que tenga acceso a esa VLAN y configura su interfaz con los parámetros de esa red.

Para cada equipo, anota un nombre único, su IP de administración y qué quieres comprobar.

| Quieres comprobar | Selecciona | Qué necesita la red |
| --- | --- | --- |
| Si el equipo responde a ping | ICMP | Solicitud y respuesta ICMP entre el monitor y el equipo |
| Si un servicio acepta conexiones | TCP | El puerto TCP real del servicio, por ejemplo 443 si el equipo ofrece HTTPS |
| Si un equipo expone datos SNMP | SNMP opcional | UDP 161 por defecto y acceso de solo lectura desde la IP del monitor |

La latencia de ICMP mide el viaje de ida y vuelta del ping. En TCP mide el tiempo de apertura de la conexión. Un equipo puede bloquear ping y seguir operativo por TCP. Un puerto abierto tampoco confirma la calidad de una señal de video.

## 2. Descarga y prueba el demo

1. Descarga el archivo `broadcast-net-monitor-v0.6.0.zip` de la [página de releases](https://github.com/restidavid/broadcast-net-monitor/releases).
2. En la Raspberry Pi o PC Linux, abre una terminal en la carpeta que contiene el ZIP. Instala las dependencias y extrae el archivo.

```sh
sudo apt update
sudo apt install python3 python3-venv iputils-ping iproute2 unzip
unzip broadcast-net-monitor-v0.6.0.zip
cd broadcast-net-monitor
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python monitor.py --demo
```

3. En un navegador del host, entra a [http://127.0.0.1:8080](http://127.0.0.1:8080). La consola de audio simula una caída y recuperación. El demo usa datos de ejemplo y no envía pruebas a equipos reales.
4. Deja abierta esa terminal mientras usas el demo. Para detenerlo, pulsa **Ctrl+C** en la terminal.

### Si el monitor está en otra PC o en una Raspberry Pi sin pantalla

Habilita SSH en el host y toma nota de su IP con `ip -br -4 addr`. En una terminal de la computadora desde la que vas a ver el dashboard, ejecuta:

```sh
ssh -N -L 8080:127.0.0.1:8080 USUARIO@IP_DEL_MONITOR
```

Sustituye `USUARIO` e `IP_DEL_MONITOR`. Deja abierto el túnel y visita [http://127.0.0.1:8080](http://127.0.0.1:8080) desde esa computadora. Si allí el puerto 8080 está ocupado, cambia el primer `8080` del comando por `8081` y abre `http://127.0.0.1:8081`. Consulta la [guía oficial de acceso remoto de Raspberry Pi](https://www.raspberrypi.com/documentation/computers/remote-access.html) si necesitas habilitar SSH.

## 3. Agrega tu primer equipo real

Detén el demo. Desde la carpeta del proyecto, crea una configuración vacía **solo si todavía no tienes `devices.yaml`**:

```sh
test -e devices.yaml || printf 'devices: []\n' > devices.yaml
.venv/bin/python monitor.py
```

Abre el dashboard y selecciona **Targets → Add a target**. Escribe un nombre, la IP o el DNS, el grupo y el tipo de prueba. Si eliges TCP, indica el puerto del servicio que quieres comprobar. Pulsa **Save target** y espera a que se ejecute la siguiente prueba.

Puedes cargar tus equipos por YAML si ya tienes un inventario. Usa [devices.example.yaml](../devices.example.yaml) como referencia y reemplaza las direcciones de ejemplo por las IP de administración reales. Las entradas guardadas en **Targets** tienen prioridad sobre las del YAML con el mismo nombre. Cambia nombre, IP y grupo según corresponda al crear un nuevo equipo. Para conservar el historial, el editor mantiene fijo el nombre de un equipo existente.

Los cambios del editor se guardan en `history.sqlite3`, en la misma carpeta que el YAML en ejecución manual. Conserva ese archivo para mantener objetivos e historial. Los cambios en el demo se descartan al detenerlo.

## 4. Usa el dashboard en una TV

Abre **TV mode** y pulsa **Full screen** en el navegador. Puedes entrar directamente con `?view=tv` al final de la URL del dashboard. Una caída confirmada aparece en rojo con una respiración suave. Si el navegador tiene activada la reducción de movimiento, la alarma permanece fija. Para salir de pantalla completa, pulsa **Esc**.

Para una TV con una mini PC conectada, usa el navegador de esa PC. Si el servicio corre en otro host, abre el túnel SSH desde la mini PC antes de abrir la vista TV. Mantén el dashboard en loopback siempre que puedas. El servidor integrado carece de login y TLS. Si el administrador habilita un listener en la LAN, limita el acceso a una red de administración de confianza. El editor se desactiva en los listeners de LAN. Evita publicar el puerto en Internet.

## 5. Instala como servicio permanente

Detén el monitor manual con **Ctrl+C** y sigue los [pasos de instalación con systemd](../README.md#run-at-boot-with-systemd) desde la carpeta que contiene el código. Si ya agregaste equipos desde la web en una ejecución manual, instala `devices.yaml` con esos pasos. Justo antes de ejecutar `systemctl enable --now` por primera vez, copia la base de datos con el monitor manual detenido:

```sh
sudo install -d -m 750 -o broadcast-monitor -g broadcast-monitor /var/lib/broadcast-net-monitor
sudo install -m 600 -o broadcast-monitor -g broadcast-monitor history.sqlite3 /var/lib/broadcast-net-monitor/history.sqlite3
```

Omite la copia si configuraste los objetivos solo en YAML y todavía no hay base de datos. Si ya existe un servicio con historial, sigue el [procedimiento de actualización](../README.md#upgrade-an-existing-installation).

Comprueba el servicio y revisa los mensajes recientes:

```sh
sudo systemctl status broadcast-net-monitor --no-pager
sudo journalctl -u broadcast-net-monitor -n 50 --no-pager
```

## 6. Diagnóstico rápido

Ejecuta los comandos de red **en el host o VM donde corre el monitor**. Cambia `192.168.20.40` por la IP real del equipo.

```sh
ip -br -4 addr
ip route get 192.168.20.40
ping -c 3 192.168.20.40
```

| Síntoma | Qué revisar |
| --- | --- |
| El navegador no conecta | Confirma que el proceso está activo. Si usas otro equipo, revisa el túnel SSH y el número de puerto local. |
| Modo TV muestra 404 | Verifica que ejecutas v0.6.0, que reiniciaste el proceso tras actualizar y que la URL termina en `/?view=tv` en el mismo puerto del dashboard. |
| El equipo aparece offline | Prueba desde el host del monitor. Confirma la IP, máscara, VLAN, ruta de regreso y firewall. Si el dispositivo bloquea ICMP, prueba un puerto TCP que el equipo tenga abierto. |
| No aparece en Local neighbors | Confirma que el equipo está en un enlace local. Para un equipo en otra VLAN, agrega su IP manualmente si la red permite alcanzarla. |
| SNMP tarda o devuelve error | Verifica UDP 161, versión, usuario o comunidad, permisos del perfil y que el OID exista en ese modelo. Consulta [la configuración SNMP](../README.md#snmp-logs). |
| Editaste el YAML y el objetivo no cambió | Revisa si ya existe una entrada con ese nombre en **Targets**. La entrada web tiene prioridad. |
| El servicio no arranca | Revisa `journalctl`. Comprueba que instalaste las dependencias, que el servicio puede leer el YAML y que puede escribir en su directorio de datos. |

Para validar TCP puedes instalar `netcat-openbsd` y ejecutar `nc -vz -w 3 192.168.20.40 443`, usando el puerto que configuraste. Si falla, verifica que el equipo escuche en ese puerto y que el firewall lo permita.
