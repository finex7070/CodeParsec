---
name: memory
description: Dauerhaftes Merken und Wiederfinden von Wissen für dieses Projekt und projektübergreifend. Nutzen, wenn der Nutzer etwas merken lassen will („merke dir …“, „ab jetzt immer …“, „vergiss nicht …“) oder wenn eine Entscheidung, Konvention oder nicht offensichtliche Erkenntnis festgehalten werden soll. Ersetzt das eingebaute Auto-Memory: nicht in das memory-Verzeichnis schreiben, sondern `codeparsec memory add` aufrufen.
---

# Memory

Einträge landen im Memory-Graph von CodeParsec, nicht in Dateien.

- Speichern: `codeparsec memory add --type <entscheidung|konvention|bug|erkenntnis|offen> [--global] [--anchor <Datei>] "<Text>"`
- Suchen: `codeparsec memory search "<Begriffe>"`

Standard ist das Projekt. `--global` nur für Dinge, die über Projekte hinweg gelten (Vorlieben, allgemeine Konventionen).
Mehrere Einträge in einem Aufruf: den Befehl mit mehreren `"<Text>"` aufrufen.
