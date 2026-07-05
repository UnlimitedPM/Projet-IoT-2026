import time
import math
import network
import json
import os
from machine import I2C, Pin
from lsm6dsox import LSM6DSOX
from umqtt.simple import MQTTClient

# --- CONFIGURATION RESEAU & MQTT ---
WIFI_SSID = "Ton_Nom_de_WiFi "  # 👈 REMPLACE PAR LE NOM DE TON RESEAU !" (et oui l'espace a la fin est important)
WIFI_PASSWORD = "password_wifi"  # 👈 REMPLACE PAR LE MOT DE PASSE DE TON RESEAU !

MQTT_BROKER = "10.224.XX.XX"  # 👈 REMPLACE PAR LA VRAIE IP DE TON PC !
MQTT_PORT = 1883
MQTT_TOPIC_VOLUME = "smartbottle/poc/volume"
MQTT_TOPIC_STATUT = "smartbottle/poc/status"
MQTT_TOPIC_CONFIG = "smartbottle/poc/config"
MQTT_CLIENT_ID = "Arduino_RP2040_Bottle_TEST_99" # ID rafraîchi pour éviter les conflits

# --- INITIALISATION MATERIELLE ---
print("Initialisation electrique en cours...")
time.sleep(2.0)

i2c = I2C(0, scl=Pin(13), sda=Pin(12)) 
imu = LSM6DSOX(i2c)

CONFIG_FILE = "config_bouteille.json"
base_structures = {
    "profil_actif": "profil_1",
    "profils": {
        "profil_1": {"nom": "Bouteille 1", "poids_vide": 300.0, "poids_pleine": 1300.0, "debit_ml_par_sec": 20.0},
        "profil_2": {"nom": "Bouteille 2", "poids_vide": 250.0, "poids_pleine": 750.0, "debit_ml_par_sec": 15.0}
    }
}

config_systeme = {}
total_eau_journee = 0.0      
volume_eau_restant = 0.0
derniere_action_boire = time.ticks_ms()
client = None

en_cours_de_calibration = False
etape_calibration = 0
durees_calib = [2.0, 4.0, 6.0]
index_duree = 0
debits_calcules = []
temps_debut_calib_etape = 0

def sauvegarder_tout(data_to_save):
    try:
        with open(CONFIG_FILE, "w") as f:
            json.dump(data_to_save, f)
        print("[FLASH] Fichier JSON mis a jour.")
        if client:
            try:
                client.publish("smartbottle/poc/liste_profils", json.dumps(data_to_save["profils"]).encode())
            except:
                pass
    except Exception as e:
        print(f"[FLASH] Echec de la mise a jour : {e}")

def charger_tous_les_profiles():
    try:
        if CONFIG_FILE in os.listdir():
            with open(CONFIG_FILE, "r") as f:
                data = json.load(f)
                if data and "profils" in data:
                    return data
    except Exception as e:
        print(f"[FLASH] Erreur lecture : {e}")
    return base_structures

def appliquer_profil_actif():
    global config_systeme, volume_eau_restant
    data = charger_tous_les_profiles()
    p_actif = data.get("profil_actif", "profil_1")
    
    if p_actif not in data["profils"]:
        p_actif = "profil_1"
        
    config_systeme = data["profils"][p_actif]
    volume_eau_restant = config_systeme.get("poids_pleine", 1300.0) - config_systeme.get("poids_vide", 300.0)
    
    print(f"[PROFIL] Actif : {config_systeme.get('nom', 'Inconnu')}")
    
    if client:
        try:
            client.publish("smartbottle/poc/liste_profils", json.dumps(data["profils"]).encode())
            client.publish(MQTT_TOPIC_STATUT, f"CURRENT_PROFILE:{config_systeme.get('nom', 'Inconnu')}".encode())
        except:
            pass

def reception_message_mqtt(topic, msg):
    global volume_eau_restant, en_cours_de_calibration, etape_calibration, index_duree, debits_calcules, temps_debut_calib_etape
    try:
        payload = msg.decode().strip()
        print(f"\n[MQTT RCV] Commande recue : {payload}")
        
        if payload.startswith("SWITCH:"):
            id_p = payload.split(":")[1]
            data = charger_tous_les_profiles()
            if f"profil_{id_p}" in data["profils"]:
                data["profil_actif"] = f"profil_{id_p}"
                sauvegarder_tout(data)
                appliquer_profil_actif()
                client.publish(MQTT_TOPIC_STATUT, f"PROFILE_CHANGED:{id_p}".encode())
                
        elif payload.startswith("CALIB_START:"):
            parts = payload.split(":")
            nom_p = parts[1]
            id_p = parts[2]
            
            data = charger_tous_les_profiles()
            data["profils"][f"profil_{id_p}"] = {"nom": nom_p}
            data["profil_actif"] = f"profil_{id_p}"
            sauvegarder_tout(data)
            
            en_cours_de_calibration = True
            etape_calibration = 1
            client.publish(MQTT_TOPIC_STATUT, b"WAITING_EMPTY_WEIGHT")
            
        elif payload.startswith("SET_WEIGHT:") and en_cours_de_calibration:
            poids = float(payload.split(":")[1])
            data = charger_tous_les_profiles()
            p_actif = data["profil_actif"]
            
            if etape_calibration == 1:
                data["profils"][p_actif]["poids_vide"] = poids
                sauvegarder_tout(data)
                etape_calibration = 2
                client.publish(MQTT_TOPIC_STATUT, b"WAITING_FULL_WEIGHT")
                
            elif etape_calibration == 2:
                data["profils"][p_actif]["poids_pleine"] = poids
                sauvegarder_tout(data)
                etape_calibration = 3
                index_duree = 0
                debits_calcules = []
                client.publish(MQTT_TOPIC_STATUT, f"READY_TEST:{durees_calib[index_duree]}".encode())
                
        elif payload == "START_DRINK_TEST" and etape_calibration == 3:
            etape_calibration = 4
            temps_debut_calib_etape = time.ticks_ms()
            client.publish(MQTT_TOPIC_STATUT, b"DRINKING_TEST_NOW")
            
        # 👇 BLOC DE CALIBRATION SECURISE CONTRE LE BUG DU 0 ML/S 👇
        elif payload.startswith("SET_DRANK_ML:") and etape_calibration == 5:
            try:
                raw = payload.split(":")[1].strip()
                ml_bus = float(raw)

                # Valeur invalide → on rejette et on redemande, sans bloquer la calibration
                if ml_bus <= 0:
                    print(f"[CALIB] ⚠️ Volume invalide reçu ({ml_bus} mL), saisie ignorée.")
                    client.publish(MQTT_TOPIC_STATUT, b"INVALID_ML_INPUT")
                    # On reste en étape 5, Node-RED doit renvoyer une valeur correcte
                    return

                duree_test = durees_calib[index_duree]
                debit_etape = ml_bus / duree_test
                debits_calcules.append(debit_etape)
                print(f"[CALIB] Étape {index_duree+1} : {ml_bus} mL en {duree_test}s → {debit_etape:.2f} mL/s")

                index_duree += 1
                if index_duree < len(durees_calib):
                    etape_calibration = 3
                    client.publish(MQTT_TOPIC_STATUT, f"READY_TEST:{durees_calib[index_duree]}".encode())
                else:
                    data = charger_tous_les_profiles()
                    p_actif = data["profil_actif"]
                    debit_moyen = sum(debits_calcules) / len(debits_calcules)
                    data["profils"][p_actif]["debit_ml_par_sec"] = debit_moyen
                    sauvegarder_tout(data)

                    en_cours_de_calibration = False
                    etape_calibration = 0
                    appliquer_profil_actif()
                    client.publish(MQTT_TOPIC_STATUT, f"CALIB_DONE:{debit_moyen:.2f}".encode())

            except ValueError as e:
                print(f"[CALIB] ⚠️ Valeur non parseable : '{payload}' → {e}")
                client.publish(MQTT_TOPIC_STATUT, b"INVALID_ML_INPUT")
                # Même chose : on reste en étape 5 et on attend une nouvelle saisie
                
        elif payload == "CANCEL":
            en_cours_de_calibration = False
            etape_calibration = 0
            index_duree = 0
            debits_calcules = []
            print("[CALIB] Calibration annulee.")
            
            data = charger_tous_les_profiles()
            p_actif = data.get("profil_actif", "profil_1")
            
            if p_actif != "profil_1" and p_actif != "profil_2":
                if p_actif in data["profils"]:
                    del data["profils"][p_actif]
                data["profil_actif"] = "profil_1"
                sauvegarder_tout(data)
            
            client.publish(MQTT_TOPIC_STATUT, b"CALIB_CANCELLED")
            appliquer_profil_actif()
            
    except Exception as e:
        print(f"[MQTT RCV] Erreur : {e}")

def connecter_wifi():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if wlan.isconnected(): 
        wlan.disconnect()
        time.sleep(0.5)
    print(f"[WIFI] Connexion a {WIFI_SSID}...")
    wlan.connect(WIFI_SSID, WIFI_PASSWORD)
    tentatives = 0
    while not wlan.isconnected() and tentatives < 40: 
        time.sleep(0.5)
        tentatives += 1
    if wlan.isconnected():
        print(f"[WIFI] Connecte ! IP : {wlan.ifconfig()[0]}")
    return wlan.isconnected()

def connecter_mqtt():
    global client
    try:
        tmp_client = MQTTClient(MQTT_CLIENT_ID, MQTT_BROKER, port=MQTT_PORT)
        tmp_client.set_callback(reception_message_mqtt)
        tmp_client.connect()
        tmp_client.subscribe(MQTT_TOPIC_CONFIG)
        client = tmp_client 
        print("[MQTT] Connecte au broker.")
        return True
    except Exception as e:
        print(f"[MQTT] Échec connexion : {e}")
        client = None 
        return False

def obtenir_angle():
    try:
        _, _, az = imu.read_accel()
        return math.acos(max(-1.0, min(1.0, az))) * (180.0 / math.pi)
    except OSError: 
        return 0.0

# --- LANCEMENT INITIAL ---
wifi_ok = connecter_wifi()
mqtt_ok = connecter_mqtt() if wifi_ok else False
appliquer_profil_actif()

statut_actuel = "STILL"
debut_gorgee = 0
dernier_heartbeat = time.ticks_ms()
dernier_essai_mqtt = time.ticks_ms()

print("\n--- ÉCOUTE DES ACTIONS DEMARRÉE ---")
print("Pose la bouteille à plat ou incline-la pour tester.\n")

# --- BOUCLE PRINCIPALE ---
while True:
    # 1. GESTION DES MESSAGES ET TIMER MQTT (Si connecte)
    if wifi_ok and client is not None:
        try: 
            client.check_msg()
            
            # --- Heartbeat toutes les 25s ---
            if time.ticks_diff(time.ticks_ms(), dernier_heartbeat) >= 25000:
                client.ping()
                dernier_heartbeat = time.ticks_ms()
                print("[SYS] Heartbeat envoyé (Wi-Fi maintenu éveillé)")
                
            # --- Alerte Inactivité (2h / 7200000 ms) ---
            if not en_cours_de_calibration and time.ticks_diff(time.ticks_ms(), derniere_action_boire) >= 7200000:
                client.publish(MQTT_TOPIC_STATUT, b"REMIND_TO_DRINK")
                derniere_action_boire = time.ticks_ms() 
                print("[ALERTE] Rappel d'inactivité envoyé à Node-RED !")
                
        except Exception as e: 
            print(f"[MQTT] Déconnexion détectée ({e}).")
            client = None
            dernier_essai_mqtt = time.ticks_ms()

    # 2. STRATÉGIE DE RECONNEXION NON-BLOQUANTE (Toutes les 5s)
    elif wifi_ok and client is None:
        if time.ticks_diff(time.ticks_ms(), dernier_essai_mqtt) >= 5000:
            print("[MQTT] Reconnexion automatique au broker...")
            connecter_mqtt()
            dernier_essai_mqtt = time.ticks_ms()
            
    # 3. LOGIQUE PHYSIQUE (S'exécute toujours en continu)
    angle = obtenir_angle()
    
    if en_cours_de_calibration and etape_calibration == 4:
        temps_ecoule_calib = time.ticks_diff(time.ticks_ms(), temps_debut_calib_etape) / 1000.0
        if temps_ecoule_calib >= durees_calib[index_duree]:
            etape_calibration = 5
            if client:
                try: client.publish(MQTT_TOPIC_STATUT, b"WAITING_ML_INPUT")
                except: pass

    if not en_cours_de_calibration:
        if statut_actuel == "STILL":
            if angle >= 60.0:
                statut_actuel = "DRINKING"
                debut_gorgee = time.ticks_ms()
                print("[STATUT] 🥤 Début de gorgée détecté (Angle >= 60°)")
    
        elif statut_actuel == "DRINKING":
            temps_ecoule = time.ticks_diff(time.ticks_ms(), debut_gorgee) / 1000.0
            if temps_ecoule > 10.0:
                statut_actuel = "BLOCKED"
                print("[STATUT] ⚠️ Temps max dépassé (10s), calcul bloqué.")
            elif angle < 60.0:
                statut_actuel = "STILL"
                derniere_action_boire = time.ticks_ms() 
                
                if 1.0 <= temps_ecoule <= 10.0:
                    volume_gorgee = temps_ecoule * config_systeme.get("debit_ml_par_sec", 20.0)
                    total_eau_journee += volume_gorgee
                    volume_eau_restant = max(0.0, volume_eau_restant - volume_gorgee)
                    
                    print(f"[ACTION] 🛑 Fin de gorgée. Durée: {temps_ecoule:.1f}s | Volume calculé: {volume_gorgee:.1f}mL")
                    
                    if volume_eau_restant <= 100.0:
                        if client:
                            try: client.publish(MQTT_TOPIC_STATUT, b"FILL_BOTTLE")
                            except: pass
                        volume_eau_restant = config_systeme.get("poids_pleine", 1300.0) - config_systeme.get("poids_vide", 300.0)
                    
                    payload = f"Gorgee:{volume_gorgee:.1f}|TotalOrig:{total_eau_journee:.1f}|TotalJournee:{total_eau_journee:.1f}|Restant:{volume_eau_restant:.1f}"
                    if client:
                        try: 
                            client.publish(MQTT_TOPIC_VOLUME, payload.encode())
                            print(f"[MQTT] Payload envoyé ➔ {payload}")
                            dernier_heartbeat = time.ticks_ms() 
                        except: 
                            print("[MQTT] Échec de l'envoi du payload.")
    
        elif statut_actuel == "BLOCKED":
            if angle <= 45.0:
                statut_actuel = "STILL"
                derniere_action_boire = time.ticks_ms()
                print("[STATUT] 🔄 Bouteille reposée, retour à l'état STILL.")

    time.sleep(0.05)