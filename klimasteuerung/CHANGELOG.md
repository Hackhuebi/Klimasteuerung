# Changelog

## 0.3.0
- Einstellungen in der App (Zahnrad oben rechts): Wunschtemperatur nachts pro Raum, Spielraum, Nachtzeiten,
  Reihenfolge, Heizen erlauben, Schaltgrenzen, Sensoren
- Einstellungen aus der App haben Vorrang vor dem Reiter „Konfiguration“

## 0.2.1
- Standard-Akku: Marstek Venus statt Solarbank

## 0.2.0
- Neue Oberfläche: Automatik-Schalter und Schlafpause reagieren sofort, ohne auf die Regelrunde zu warten
- Energie- und Raumwerte werden alle 15 s aufgefrischt (vorher alle 5 min)
- „Ruhe“ heißt jetzt „Schlafpause“ (1/2/3 Std.), mit Erklärung und Beenden-Knopf
- Pro Raum eine klare Zeile: Prognose für den Nachtbeginn und Wunschbereich; Fachwerte unter „Details“

## 0.1.6
- Automatik-Schalter und Ruhe-Knöpfe zeigen die Änderung sofort an (vorher erst nach bis zu 5 min)

## 0.1.5
- Verlauf wird tageweise geladen, damit die Oberfläche währenddessen erreichbar bleibt
- Protokoll zeigt Dauer jeder Seitenanfrage und des Verlaufsladens

## 0.1.4
- Seite zeigt sofort den letzten Stand (wird mit der Seite mitgeschickt)
- Nach Neustart/Update wird nur noch die Lücke im Verlauf nachgeladen statt 10 Tage

## 0.1.3
- Netzbezug wird als positiver Wert angezeigt (vorher doppelt negativ)
- Leerraum oben in der App entfernt

## 0.1.2
- Neue Option allow_heating (Standard: aus): ohne sie wird nie automatisch geheizt, nur gelernt und angezeigt

## 0.1.1
- Build repariert: festes Basis-Image statt BUILD_FROM, armv7 entfernt

## 0.1.0
- Erste Version: lernendes Raummodell, Steuerung nach PV-Überschuss, Ruhemodus pro Raum, Oberfläche
- Startet im Beobachtungsmodus: lernt und zeigt Entscheidungen, schaltet aber erst, wenn „Automatik“ an ist
