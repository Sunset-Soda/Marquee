import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

// Small box that opens at the + button: a new playlist in one click (it is named for you), or tick the playlists a video is in.
QQC2.Popup {
    id: pop
    property var video: ({})                         // {id, title, channel, channelId, thumb, dur}
    property var has: []                             // ids of the playlists the video is already in
    property Item anchorItem: null

    parent: QQC2.Overlay.overlay
    modal: false
    focus: true
    closePolicy: QQC2.Popup.CloseOnEscape | QQC2.Popup.CloseOnPressOutside
    padding: Kirigami.Units.smallSpacing
    width: Kirigami.Units.gridUnit * 16
    height: Math.min(col.implicitHeight + padding * 2, Kirigami.Units.gridUnit * 20)

    // anchor is the + button that was clicked (the popup opens beside it); without one it opens in the middle of the window
    function openFor(v, anchor) {
        video = v
        has = youtube.listsWith(v.id)
        anchorItem = anchor || null
        if (anchor && QQC2.Overlay.overlay) {
            var p = anchor.mapToItem(QQC2.Overlay.overlay, 0, 0)
            var o = QQC2.Overlay.overlay
            x = Math.max(8, Math.min(o.width - width - 8, p.x + anchor.width - width))
            y = Math.max(8, Math.min(o.height - height - 8, p.y - height - 4))
            if (p.y - height - 4 < 8) y = Math.min(o.height - height - 8, p.y + anchor.height + 4)
        } else if (QQC2.Overlay.overlay) {
            x = (QQC2.Overlay.overlay.width - width) / 2
            y = (QQC2.Overlay.overlay.height - height) / 3
        }
        open()
    }
    Connections { target: youtube; function onChanged() { if (pop.visible) pop.has = youtube.listsWith(pop.video.id) } }

    contentItem: ColumnLayout {
        id: col
        spacing: 0
        QQC2.ItemDelegate {
            Layout.fillWidth: true
            icon.name: "list-add"
            text: "New Playlist"
            font.weight: Font.DemiBold
            onClicked: {
                var id = youtube.createList("")              // named for you ("New Playlist", "New Playlist 2", …); rename it any time
                youtube.addToList(id, pop.video)
                applicationWindow().showPassiveNotification("Added to a new playlist")
                pop.close()
            }
        }
        Kirigami.Separator { Layout.fillWidth: true; visible: youtube.myLists.length > 0 }
        ListView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.preferredHeight: Math.min(contentHeight, Kirigami.Units.gridUnit * 14)
            visible: count > 0
            clip: true
            model: youtube.myLists
            QQC2.ScrollBar.vertical: QQC2.ScrollBar {}
            delegate: QQC2.CheckDelegate {
                required property var modelData
                width: ListView.view.width
                text: modelData.title + "  (" + modelData.count + ")"
                checked: pop.has.indexOf(modelData.id) >= 0
                onClicked: {
                    if (checked) youtube.addToList(modelData.id, pop.video)
                    else youtube.removeFromList(modelData.id, pop.video.id)
                }
            }
        }
    }
}
