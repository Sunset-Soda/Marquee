import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import QtQuick.Dialogs
import org.kde.kirigami as Kirigami

// Torrents: paste a magnet link or pick a .torrent file of your own; it plays while it downloads.
Kirigami.Page {
    id: pg
    title: "Torrents"

    property var music
    property var pod

    function speed(b) { return b > 1048576 ? (b / 1048576).toFixed(1) + " MB/s" : Math.round(b / 1024) + " KB/s" }

    Component.onDestruction: torrents.stop()

    ColumnLayout {
        anchors.centerIn: parent
        width: Math.min(parent.width - Kirigami.Units.gridUnit * 2, Kirigami.Units.gridUnit * 36)
        spacing: Kirigami.Units.largeSpacing

        Kirigami.InlineMessage {
            Layout.fillWidth: true
            visible: !torrents.available
            type: Kirigami.MessageType.Warning
            text: torrents.hint
        }
        Kirigami.InlineMessage {
            Layout.fillWidth: true
            visible: torrents.error !== ""
            type: Kirigami.MessageType.Error
            text: torrents.error
        }

        QQC2.Label {
            Layout.fillWidth: true
            wrapMode: Text.Wordwrap
            text: "Open a magnet link or a .torrent file of your own. The biggest video in it plays while it downloads. " +
                  "What it downloads is deleted when you stop or close it."
            opacity: 0.8
        }

        RowLayout {
            Layout.fillWidth: true
            enabled: torrents.available && torrents.phase === "idle"
            QQC2.TextField {
                id: link
                Layout.fillWidth: true
                placeholderText: "magnet:?xt=urn:btih:…"
                onAccepted: torrents.open(text)
            }
            QQC2.Button { text: "Play"; onClicked: torrents.open(link.text) }
            QQC2.Button { text: "Open .torrent…"; icon.name: "document-open"; onClicked: picker.open() }
        }

        ColumnLayout {
            Layout.fillWidth: true
            visible: torrents.phase !== "idle"
            spacing: Kirigami.Units.smallSpacing
            QQC2.Label {
                Layout.fillWidth: true
                elide: Text.ElideMiddle
                font.bold: true
                text: torrents.phase === "metadata" ? "Looking for the torrent…" : (torrents.info.name || "")
            }
            QQC2.ProgressBar {
                Layout.fillWidth: true
                indeterminate: torrents.phase === "metadata"
                value: torrents.info.progress || 0
            }
            QQC2.Label {
                Layout.fillWidth: true
                opacity: 0.8
                text: torrents.phase === "metadata" ? "Finding people who share it…"
                      : (torrents.phase === "buffering" ? "Getting the start of the video… " : "") +
                        Math.round((torrents.info.progress || 0) * 100) + "%  ·  " + pg.speed(torrents.info.down || 0) +
                        "  ·  " + (torrents.info.peers || 0) + " peers"
            }
            RowLayout {
                QQC2.Button { text: "Play again"; visible: torrents.phase === "playing"; onClicked: torrents.replay() }
                QQC2.Button { text: "Stop"; onClicked: torrents.stop() }
            }
        }
    }

    FileDialog {
        id: picker
        title: "Open a .torrent file"
        nameFilters: ["Torrent files (*.torrent)"]
        onAccepted: torrents.openFile(selectedFile.toString())
    }
}
