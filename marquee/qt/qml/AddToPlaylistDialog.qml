import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

// Pick one of your own playlists to put a video in (or take it out of), or start a new one with it.
Kirigami.Dialog {
    id: dlg
    property var video: ({})                         // {id, title, channel, channelId, thumb, dur}
    property var has: []                             // ids of the playlists the video is already in
    title: "Add to Playlist"
    standardButtons: Kirigami.Dialog.Close
    padding: Kirigami.Units.largeSpacing
    preferredWidth: Kirigami.Units.gridUnit * 24

    function openFor(v) {
        video = v
        has = youtube.listsWith(v.id)
        newName.text = ""
        open()
    }
    Connections { target: youtube; function onChanged() { if (dlg.visible) dlg.has = youtube.listsWith(dlg.video.id) } }

    ColumnLayout {
        spacing: Kirigami.Units.largeSpacing
        QQC2.Label {
            Layout.fillWidth: true
            text: dlg.video.title || ""
            elide: Text.ElideRight
            opacity: 0.7
        }
        ListView {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(contentHeight, Kirigami.Units.gridUnit * 14)
            visible: count > 0
            clip: true
            model: youtube.myLists
            delegate: QQC2.CheckDelegate {
                required property var modelData
                width: ListView.view.width
                text: modelData.title + "  (" + modelData.count + ")"
                checked: dlg.has.indexOf(modelData.id) >= 0
                onClicked: {
                    if (checked) youtube.addToList(modelData.id, dlg.video)
                    else youtube.removeFromList(modelData.id, dlg.video.id)
                }
            }
        }
        QQC2.Label {
            visible: youtube.myLists.length === 0
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            opacity: 0.7
            text: "You have no playlists yet. Name one below to start it with this video."
        }
        RowLayout {
            Layout.fillWidth: true
            QQC2.TextField {
                id: newName
                Layout.fillWidth: true
                placeholderText: "New playlist name"
                onAccepted: createBtn.clicked()
            }
            QQC2.Button {
                id: createBtn
                text: "Create"
                icon.name: "list-add"
                enabled: newName.text.trim() !== ""
                onClicked: {
                    var id = youtube.createList(newName.text)
                    youtube.addToList(id, dlg.video)
                    newName.text = ""
                }
            }
        }
    }
}
