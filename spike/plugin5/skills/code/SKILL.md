---
name: code
description: Große Code-Dateien sparsam lesen. `codeparsec code outline <Datei>` zeigt nur Typen und Methoden-Signaturen mit Zeilennummern, `codeparsec code read <Datei> <Symbol>` liest eine einzelne Methode oder Klasse. Nutzen, bevor eine Code-Datei mit mehr als einigen hundert Zeilen ganz gelesen wird.
---

# Code sparsam lesen

Beide Befehle laufen in der Bash und brauchen kein geladenes Projekt.

- `codeparsec code outline <Datei>`: Namespaces, Typen und Signaturen aller Mitglieder mit Zeilennummern, ohne Rümpfe. Etwa ein Zehntel der Dateigröße.
- `codeparsec code read <Datei> <Symbol>`: eine einzelne Methode oder Klasse mit Zeilenbereich. `<Symbol>` ist `Name`, `Typ.Name`, `Name(int,string)` oder `Name:ZEILE`.

Vorgehen: erst den Umriss holen, dann nur die Symbole lesen, die für die Aufgabe gebraucht werden. Die ganze Datei mit Read lesen, wenn sie editiert werden soll oder klein ist.
