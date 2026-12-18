# ServerBeheer

Eén Docker-container met een beheerpagina voor je Ubuntu- en Windows-servers:
beschikbare updates bekijken, updates installeren en servers herstarten.

Er hoeft niets op de servers geïnstalleerd te worden. De container logt in via
**SSH** (Ubuntu/Debian) of **WinRM** (Windows).

## Starten

```bash
cp .env.example .env
docker compose up -d --build
```

### Als Docker-stack (Swarm of Portainer)

`docker stack deploy` bouwt zelf geen images, dus het image komt uit GitHub: bij elke push
naar `main` bouwt de workflow in `.github/workflows/docker.yml` het image en zet het op
`ghcr.io/<github-gebruiker>/serverbeheer:latest`.

1. Zet deze map in een GitHub-repository en push naar `main`; wacht tot de workflow
   onder *Actions* groen is.
2. In `stack.yml` staat het image `ghcr.io/richrdj/serverbeheer:latest`; pas dat alleen aan
   als de repository onder een ander account komt te staan.
3. Is de repository privé, log dan op de Docker-host eenmalig in met een GitHub-token
   met het recht `read:packages`:

   ```bash
   docker login ghcr.io -u <github-gebruiker>
   ```

4. Uitrollen (op een Swarm-manager; eenmalig `docker swarm init` als Swarm nog niet aan staat):

   ```bash
   docker stack deploy -c stack.yml --with-registry-auth serverbeheer
   ```

In Portainer: *Stacks > Add stack*, plak de inhoud van `stack.yml` (of kies *Repository*
en wijs naar de GitHub-repository met `stack.yml` als compose-pad).

Bijwerken naar een nieuwe versie: push naar `main`, wacht op de workflow en voer het
`docker stack deploy`-commando opnieuw uit (of gebruik *Pull and redeploy* in Portainer).

### Eerste keer openen

Open daarna `http://<docker-host>:9494`. De eerste keer vraagt de pagina je een
beheeraccount aan te maken (gebruikersnaam + wachtwoord van minimaal 10 tekens); daarna
log je daarmee in. Doe dit direct na het starten: zolang er geen account is, kan iedereen
die de pagina bereikt het aanmaken. Het wachtwoord wijzig je later via
"Wachtwoord wijzigen" rechtsboven.

Wachtwoord vergeten? Verwijder het account, dan verschijnt het aanmaakscherm opnieuw
(je servers blijven staan):

```bash
docker compose exec serverbeheer python -c "import sqlite3; c=sqlite3.connect('/data/beheer.db'); c.execute('DELETE FROM users'); c.commit()"
```

## Servers voorbereiden

### Ubuntu / Debian

- SSH bereikbaar vanaf de Docker-host (standaard poort 22).
- Een gebruiker met sudo-rechten. Bij inloggen met wachtwoord wordt dat wachtwoord ook
  voor sudo gebruikt. Bij inloggen met een SSH-key vul je óf een sudo-wachtwoord in, óf
  je geeft de gebruiker `NOPASSWD`:

  ```bash
  echo 'beheer ALL=(ALL) NOPASSWD: ALL' | sudo tee /etc/sudoers.d/beheer
  ```

### Windows Server

- WinRM inschakelen (PowerShell als administrator):

  ```powershell
  Enable-PSRemoting -Force
  ```

- Een account dat lid is van de lokale groep Administrators. Voor een domeinaccount
  vul je `DOMEIN\gebruiker` in.
- Poort 5985 (HTTP, verkeer wordt via NTLM versleuteld) of 5986 (HTTPS) open vanaf de Docker-host.
- Gebruik je een *lokaal* account dat niet de ingebouwde Administrator is, dan moet
  remote UAC-filtering uit:

  ```powershell
  New-ItemProperty -Path HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System `
    -Name LocalAccountTokenFilterPolicy -Value 1 -PropertyType DWord -Force
  ```

## Wat de knoppen doen

| Knop | Ubuntu | Windows |
|---|---|---|
| Controleren | `apt-get update` + `apt list --upgradable`, kijkt naar `/var/run/reboot-required` | Zoekt via de Windows Update-API naar niet-geïnstalleerde updates, kijkt of een herstart openstaat |
| Updaten | `apt-get upgrade --with-new-pkgs` (verwijdert nooit pakketten, behoudt bestaande configuratiebestanden) | Downloadt en installeert alle gevonden updates via een tijdelijke geplande taak onder SYSTEM |
| Updaten + herstarten | Als Updaten, daarna direct herstarten | Als Updaten, daarna direct herstarten |
| Herstarten | `shutdown -r now` | `Restart-Computer -Force` |

Na updaten en herstarten wordt de status automatisch opnieuw gecontroleerd. De knop
Updaten herstart een server nooit vanzelf. "Updaten + herstarten" herstart altijd na een
geslaagde update-run (ook als er niets te installeren was); mislukt het updaten of de
VMware-snapshot, dan wordt er niet herstart.
Alle servers worden daarnaast elke `CHECK_INTERVAL_MINUTES` minuten gecontroleerd.

## VMware-snapshot vóór updaten

Via de knop **VMware** rechtsboven koppel je een vCenter of losse ESXi-host (hostnaam,
gebruikersnaam, wachtwoord; test de verbinding met "Testen"). Daarna maakt ServerBeheer
bij elke druk op Updaten eerst een snapshot van de VM, en pas daarna worden de updates
geïnstalleerd. Mislukt de snapshot, dan wordt er niet geüpdatet.

- De snapshot is zonder geheugen en zonder quiesce (snel; vergelijkbaar met een harde
  uitval als je ernaar terugzet).
- De VM wordt gezocht op IP-adres/hostnaam (vereist VMware Tools) en anders op de naam
  van de server. Klopt dat niet, vul dan bij de server de exacte VM-naam in.
- Per server zet je de snapshot uit met het vinkje bij Bewerken (bijv. fysieke servers).
- Standaard worden eerdere snapshots waarvan de naam met "ServerBeheer" begint eerst
  verwijderd, zodat er per VM maximaal één blijft staan. Andere snapshots blijven ongemoeid.
- Het VMware-account heeft de rechten *Virtual machine > Snapshot management > Create
  snapshot*, *Remove snapshot* en (voor terugzetten) *Revert to snapshot* en
  *Interaction > Power on* nodig.

### Snapshots beheren

De knop **Snapshots** toont alle snapshots die ServerBeheer zelf heeft gemaakt, met hun
leeftijd. Andere snapshots worden nooit getoond of aangeraakt.

- **Terugzetten** zet de hele VM terug naar het moment van de snapshot, schakelt hem weer
  in en controleert de server opnieuw. Alles wat daarna op de server is veranderd, gaat
  verloren.
- **Verwijderen** ruimt één snapshot op.
- **Automatisch opruimen:** in het VMware-venster stel je in na hoeveel dagen snapshots
  vanzelf worden verwijderd (0 = nooit). Dit wordt elk uur gecontroleerd.

## Inzicht per server

Bij elke controle worden ook opgehaald en in de tabel getoond:

- **Schijfruimte:** de volste schijf, oranje vanaf 90% en rood vanaf 95%. Houd de muis
  erboven voor alle schijven.
- **Einde ondersteuning:** een rode melding als de versie geen reguliere beveiligingsupdates
  meer krijgt (bijv. Ubuntu 18.04 zonder Ubuntu Pro), oranje als dat binnen zes maanden
  afloopt. De datums in `app/support.py` zijn indicatief.
- **Laatst bijgewerkt:** wanneer Updaten voor het laatst is geslaagd via ServerBeheer.

## VM's importeren uit VMware

Is de VMware-koppeling ingesteld, dan verschijnt de knop **Importeren uit VMware**. Die
toont alle VM's (geen templates) met besturingssysteem en IP-adres. Vink aan wat je wilt
beheren; elke VM wordt een server met het IP-adres uit VMware Tools en is meteen aan zijn
VM gekoppeld voor snapshots.

- Een login kun je in het importvenster in één keer meegeven (één voor Linux, één voor
  Windows). Laat je dat leeg, dan krijgen de servers de status "Login nodig" en stel je
  de login per server in via Bewerken.
- VM's die al als server bestaan (zelfde VM-naam, servernaam of IP-adres) worden niet
  dubbel toegevoegd.
- Alleen Windows en apt-gebaseerde Linux (Ubuntu/Debian) zijn te importeren.
- Het VMware-account heeft hiervoor alleen leesrechten op de VM's nodig.

## Beveiliging

- Deze container bewaart beheerdersgegevens van al je servers. Zet hem alleen op een
  intern beheernetwerk of achter een VPN, niet rechtstreeks aan het internet.
- Wachtwoorden en keys staan versleuteld in het volume `serverbeheer-data`. De sleutel
  staat in hetzelfde volume (`secret.key`), tenzij je `SECRET_KEY` in `.env` zet.
  Maak een back-up van het volume (en van `SECRET_KEY` als je die gebruikt).
- De pagina zelf spreekt HTTP. Zet er bij voorkeur een reverse proxy met HTTPS voor
  (Traefik, Caddy, nginx) en zet dan `COOKIE_SECURE=true`.
- De SSH host key van een server wordt bij de eerste verbinding vastgelegd. Verandert
  die later, dan weigert ServerBeheer te verbinden totdat je hem bij Bewerken reset.
