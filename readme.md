# 🍼 SmartBottle — Connected Water Bottle (POC)

A hydration-tracking system built on an **Arduino Nano RP2040 Connect** board with an onboard IMU (LSM6DSOX). It detects sips by tilt angle, computes the volume drunk, and streams the data over **MQTT** to a **Node-RED** dashboard.

---

## 📐 Architecture

```
┌─────────────────────────┐        Wi-Fi / MQTT        ┌──────────────────────────┐
│  Arduino Nano RP2040     │ ───────────────────────▶   │   Mosquitto (broker)    │
│  Connect + LSM6DSOX      │ ◀───────────────────────   │      Docker             │
│  (main.py / MicroPython) │                             └────────────┬─────────────┘
└─────────────────────────┘                                          │
                                                                       ▼
                                                          ┌──────────────────────────┐
                                                          │   Node-RED (Dashboard)  │
                                                          │      Docker             │
                                                          └──────────────────────────┘
```

- **Sensor**: detects the bottle's tilt angle via the accelerometer.
- **Embedded logic**: turns the tilt angle + sip duration into a volume (mL), based on a flow rate calibrated per bottle profile.
- **MQTT**: transport layer for data and commands between the board and Node-RED.
- **Node-RED**: control interface / dashboard (consumption chart, profile management, calibration).

---

## 🧰 Tech stack

| Component | Technology |
|---|---|
| Microcontroller | Arduino Nano RP2040 Connect |
| Firmware | MicroPython |
| Motion sensor | LSM6DSOX (accelerometer + gyro, I2C) |
| MQTT broker | Eclipse Mosquitto (Docker) |
| Dashboard / server-side logic | Node-RED (Docker) |
| Orchestration | Docker Compose |

---

## 📁 Repository structure

```
.
├── main.py                 # MicroPython firmware running on the RP2040
├── docker-compose.yml      # Mosquitto + Node-RED stack
├── flows_Node_Red.json     # Node-RED flow (dashboard + logic)
└── mosquitto/
    ├── config/mosquitto.conf
    ├── data/
    └── log/
```

---

## ⚙️ Firmware behavior (`main.py`)

### Sip detection

The board continuously reads the bottle's tilt angle (Z-axis of the accelerometer) and drives a state machine:

| State | Condition |
|---|---|
| `STILL` | Bottle flat / at rest (angle < 60°) |
| `DRINKING` | Bottle tilted ≥ 60° → sip started |
| `BLOCKED` | Sip has lasted more than 10 s (guards against bad readings) |

When the bottle comes back down below 60° after a valid sip (between 1 s and 10 s), the volume drunk is computed as:

```
sip_volume = tilt_duration × flow_rate_ml_per_sec
```

`flow_rate_ml_per_sec` depends on the **active profile** (calibrated bottle).

### Bottle profile management

Profiles are stored locally on the board in `config_bouteille.json`:

```json
{
  "profil_actif": "profil_1",
  "profils": {
    "profil_1": {"nom": "Bottle 1", "poids_vide": 300.0, "poids_pleine": 1300.0, "debit_ml_par_sec": 20.0},
    "profil_2": {"nom": "Bottle 2", "poids_vide": 250.0, "poids_pleine": 750.0, "debit_ml_par_sec": 15.0}
  }
}
```

Each profile contains:
- `poids_vide` / `poids_pleine` (empty/full weight) → used to derive the total available volume (full weight − empty weight).
- `debit_ml_par_sec` (flow rate) → used to convert a tilt duration into a volume.

### Calibrating a new profile (sequence driven by Node-RED)

1. `CALIB_START:<name>:<id>` → creates a new profile and starts calibration.
2. `SET_WEIGHT:<weight>` (1st message) → empty weight.
3. `SET_WEIGHT:<weight>` (2nd message) → full weight.
4. `START_DRINK_TEST` → starts a timed sip test (2 s, then 4 s, then 6 s).
5. `SET_DRANK_ML:<volume>` → the user enters how many mL were actually drunk during the test.
6. After the 3 tests, the average flow rate (`debit_ml_par_sec`) is computed and saved automatically.
7. `CANCEL` at any point → cancels the calibration and deletes the temporary profile.

### MQTT topics used

| Topic | Direction | Description |
|---|---|---|
| `smartbottle/poc/volume` | Board → Node-RED | Sip volume + daily totals |
| `smartbottle/poc/status` | Board → Node-RED | System states (calibration, alerts, active profile…) |
| `smartbottle/poc/config` | Node-RED → Board | Commands (switch profile, calibration…) |
| `smartbottle/poc/liste_profils` | Board → Node-RED | List of saved profiles (JSON) |

#### `volume` payload format
```
Gorgee:<mL>|TotalOrig:<mL>|TotalJournee:<mL>|Restant:<mL>
```
(`Gorgee` = sip, `TotalOrig`/`TotalJournee` = daily total, `Restant` = remaining volume)

#### Notable status messages
- `WAITING_EMPTY_WEIGHT`, `WAITING_FULL_WEIGHT`, `READY_TEST:<duration>`, `DRINKING_TEST_NOW`, `WAITING_ML_INPUT`, `CALIB_DONE:<flow_rate>`, `CALIB_CANCELLED`
- `CURRENT_PROFILE:<name>`, `PROFILE_CHANGED:<id>`
- `FILL_BOTTLE` → sent when the estimated remaining volume drops below 100 mL
- `REMIND_TO_DRINK` → sent after 2h with no detected sip

### Network resilience
- Wi-Fi reconnection on boot (up to 20 s of retries).
- Automatic MQTT reconnection every 5 s on disconnect.
- `ping()` (heartbeat) sent every 25 s to keep the connection alive.

---

## 🖥️ Node-RED dashboard

The `flows_Node_Red.json` flow subscribes to the MQTT topics and feeds a `node-red-dashboard` UI:

- **Daily consumption chart** (`ui_chart`) driven by the `TotalJournee` field.
- **Current sip volume display** driven by the `Gorgee` field.
- **Buttons** (`ui_button`) to switch profiles, start/cancel calibration, and launch the sip test.
- **Text inputs** (`ui_text_input`) for entering empty/full weights and the volume drunk during the test.
- **Dropdown** (`ui_dropdown`) to pick an existing profile.
- **Toast notifications** (`ui_toast`) for alerts (hydration reminder, bottle needs refilling…).
- `function` nodes parse the plain-text payloads (`key:value|key:value`) into JSON the dashboard can consume.

➡️ Once the stack is running, the dashboard is available at:
**http://localhost:1880/ui**
The flow editor is at:
**http://localhost:1880**

---

## 🐳 Running the infrastructure (Docker)

### Prerequisites
- Docker + Docker Compose installed.
- The `mosquitto/config/mosquitto.conf` file must exist (example below).

### Minimal `mosquitto.conf` example
```conf
listener 1883
allow_anonymous true
persistence true
persistence_location /mosquitto/data/
log_dest file /mosquitto/log/mosquitto.log
```
> ⚠️ `allow_anonymous true` is convenient for a POC but should be avoided in production (see Security section).

### Start
```bash
docker compose up -d
```

### Check that everything is running
```bash
docker compose ps
docker compose logs -f mosquitto
docker compose logs -f nodered
```

### Stop
```bash
docker compose down
```

---

## 🔌 Deploying the firmware on the RP2040

1. Flash MicroPython onto the **Nano RP2040 Connect**.
2. Install the required libraries on the board:
   - `umqtt.simple` (MicroPython MQTT client)
   - `lsm6dsox` (IMU driver)
3. Edit in `main.py`:
   - `WIFI_SSID` / `WIFI_PASSWORD`
   - `MQTT_BROKER` → IP address of the machine hosting the Mosquitto container (port 1883 must be reachable from the board, so they need to be on the same local network)
4. Copy `main.py` onto the board (e.g. via Thonny) and keep it named `main.py` so it runs automatically on boot.
5. IMU I2C wiring:
   - `SDA` → GPIO 12
   - `SCL` → GPIO 13

---

## 🔐 Security — points to fix before any production use

This project is a **POC**; several things should be addressed before real-world use:

- **Never commit Wi-Fi credentials in plain text in the source code.** Currently `WIFI_SSID`/`WIFI_PASSWORD` are hardcoded in `main.py`. Move them to a separate, non-versioned config file or to environment variables/secrets.
- **`allow_anonymous true`** on Mosquitto lets any client publish/subscribe to every topic. Restrict it with authentication (`password_file`) and per-topic ACLs.
- **MQTT without TLS**: traffic (and any credentials you might add) travels in plain text on the local network. Add TLS (port 8883) for anything beyond the LAN.
- Remember to change/rotate the Wi-Fi password currently visible in the code before making this repository public in any way.

---

## 🚀 Possible improvements

- MQTT authentication (username/password or certificates) + per-topic ACLs.
- Externalize network configuration (a separate, non-versioned `config.json`, or environment variables).
- Persist consumption data on the Node-RED side (database / InfluxDB) instead of keeping it in volatile memory on the board.
- Automatic reset of `total_eau_journee` (daily total) at midnight (currently only reset on board reboot).
- Sleep mode / power management for battery-powered use.

---

## 📄 License

To be defined based on the project's context (academic, internal, open-source…).
