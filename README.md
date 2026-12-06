# SELPHY Gallery

![Camera sends a photo to the gallery and the SELPHY prints the framed photo](assets/gallery-demo.gif)

A macOS Tkinter gallery for JPEGs received over FTP. Photos persist in ~/Library/Application Support/SELPHY Gallery/Photos. Auto-print starts off. Enable the switch to submit each newly received photo immediately to the selected SELPHY queue. Earlier photos can be printed using Print selected.

Use Python 3.12 with Tk, create a virtual environment, install requirements.txt, then run python gallery.py. Add the Wi-Fi SELPHY in macOS Printers & Scanners. The app periodically probes configured SELPHY printers and shows live FTP login status.

On the same trusted Wi-Fi, configure the EOS R6 Mark II for FTP with the address, port and credentials shown in the app. Use passive mode, disable Automatic transfer and enable Transfer with SET. For RAW+JPEG select JPEG only. During playback press SET on a photo to send it to the gallery. Plain FTP sends credentials and photos unencrypted. If macOS prompts, allow incoming connections for Python.
