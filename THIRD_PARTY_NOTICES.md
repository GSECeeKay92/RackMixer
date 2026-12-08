# Hinweise zu Drittkomponenten

- **Patchichi und HoustonPatchbay** werden zusammen mit ihren Original-Lizenztexten im Quellarchiv `vendor/patchichi-0.5.0.tar.gz` mitgeliefert. Dort stehen die GNU GPL in `COPYING` und die Lizenz von HoustonPatchbay in `HoustonPatchbay/LICENSE`. Das Debian-Paket enthält das Quellarchiv und beide Texte unter `/usr/share/doc/klangpult/`. Die Herkunft des Quellarchivs ist in `Patchichi.md` dokumentiert.
- **travesty** von Filipe Coelho stellt die C-Schnittstelle für VST3 bereit. Die ISC-Lizenz und der Copyright-Hinweis stehen in den Headern unter `native/travesty/` und im Debian-Paket in `vst3-abi-copyright`.
- **Carla** ist eine Systemabhängigkeit. Der Effekt-Worker bindet die Host-Bibliothek aus dem Carla-Paket ein. Carla steht unter der GNU GPL Version 2 oder jeder späteren Version. Die Ubuntu-Pakete enthalten die Lizenzhinweise der jeweiligen Komponenten. [Carla-Quellcode](https://github.com/falkTX/Carla)
