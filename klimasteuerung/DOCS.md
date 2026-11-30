# Klimasteuerung

## So arbeitet es
- Liest beim Start die letzten 10 Tage aus dem Verlauf und lernt pro Raum, wie schnell er auskühlt
  bzw. sich aufheizt (abhängig von Außentemperatur und Sonne) und wie stark die Anlage wirkt.
- Rechnet aus, welche Temperatur der Raum jetzt haben muss, damit er bei Nachtbeginn im Wunschbereich landet.
- Schaltet nur mit Überschuss: Einspeisung ≥ Leistung der Anlage + Reserve. Bei Netzbezug über
  längere Zeit wird zuerst der Raum mit der niedrigsten Priorität ausgeschaltet.
- Heiz- oder Kühlsaison ergibt sich aus dem 24-h-Mittel der Außentemperatur. Geheizt wird nur, wenn `allow_heating` an ist (Standard: aus).
- Von Hand eingeschaltete oder geänderte Anlagen werden nicht angefasst.
- Ab Nachtbeginn steuert es nicht mehr und schaltet eigene Anlagen aus.
- Startet im Beobachtungsmodus. „Automatik“ in der Oberfläche schaltet das echte Schalten ein.

## Einstellungen
Über das Zahnrad oben rechts in der App. Was dort gespeichert ist, hat Vorrang vor dem Reiter „Konfiguration“.

## Schlafpause
„Ruhe 1 h / 2 h“ friert den Raum ein (z. B. Mittagsschlaf): kein An, kein Aus, kein neuer Sollwert.

## Daikin Onecta
Die Cloud erlaubt nur eine begrenzte Zahl Anfragen pro Tag. `max_actions_per_day` begrenzt deshalb die Befehle.
