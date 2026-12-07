# ftp-photo-print-station

![Platform: macOS](https://img.shields.io/badge/platform-macOS-484848?style=flat-square) ![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?style=flat-square)

<img src="assets/gallery-demo.gif" alt="Selecting a photo on the camera, receiving it on the Mac and collecting the framed SELPHY print" width="100%">

Send a photo from camera playback to a Mac, adjust its frame, and print it at the event. The app includes its own FTP receiver, a Tkinter gallery and a print queue monitor. The setup shown above uses a Canon EOS R6 Mark II and a Canon SELPHY CP1500.

<img src="assets/print-workflow.svg" alt="Camera sends a JPEG over Wi-Fi to the FTP receiver on the Mac. The gallery saves and frames it, then sends a CUPS job to the SELPHY." width="100%">

## Set up the Mac

Connect the Mac, camera and printer to the same trusted Wi-Fi network. In **System Settings → Printers & Scanners**, add the SELPHY printer so the app can find its macOS print queue.

With Python 3.12 and Tk installed, start the gallery from the project directory:

```sh
./run_local.sh
```

The launcher creates or reuses `.venv`, installs the requirements, and opens the app in the background. Run `./run_local.sh stop` from the same checkout to stop it. Startup logs are in `.venv/gallery.log`.

The window is titled **SELPHY Gallery**. Its **Camera** panel displays the Mac’s FTP address and login details. If macOS asks whether Python can accept incoming connections, allow it so the camera can reach the receiver.

## How to set up the camera

1. On the EOS R6 Mark II, open **Communication functions → Transfer images to FTP server** and connect to the Wi-Fi network.
2. Choose **FTP** and **passive mode**. Enter the Mac address shown in the gallery, port **2121**, username **camera**, and the displayed password. Use the root folder as the destination. Plain FTP sends photos and credentials unencrypted.
3. In **FTP transfer settings**, disable **Automatic transfer** and enable **Transfer with SET**. When shooting RAW+JPEG, set **Images to transfer → Shooting RAW+JPEG → JPEG only**.
4. Open a JPEG in camera playback and press **SET**. Once its thumbnail appears on the Mac, select the photo and click **Print selected** for a first print.

## Run a print session

| Control | At launch | What it does |
| --- | --- | --- |
| Auto-rotate to vertical | On | Turns incoming landscape photos clockwise after checking camera orientation. |
| Auto-apply frame | On | Applies the selected artwork to new photos. Open the frame selector to choose from six designs. |
| Auto-print | Off | Turn on to submit each newly received photo to the selected printer as soon as processing finishes. |

Click a thumbnail to open the source and framed previews side by side. Drag to reposition, pinch or use the slider to zoom, and use the 90° buttons to rotate. The outline on the source shows the printed area. Crop edits save automatically.

Open a row’s **•••** menu to change its frame or reprint the current version. For manual batches, select several rows with **⌘-click** or **Shift-click**, then choose **Print selected**. The activity column shows the job state reported by macOS, including **Queued**, **Printing**, and **Completed**.

## Find your photos and artwork

The app keeps photos under `~/Library/Application Support/SELPHY Gallery/`. Open that folder in Finder using **⌘⇧G**.

| Folder | Contents |
| --- | --- |
| `Photos/` | Original camera JPEGs. |
| `Portrait/` | Rotated copies of incoming landscape photos. |
| `Framed/` | Framed outputs and saved crops used for printing. |

The six bundled frame templates live in `assets/frames/` in this repository.

## License

The application code is licensed under the [MIT License](LICENSE). Third-party artwork and trademarks retain their respective owners’ rights.
