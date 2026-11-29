import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

// Sits over the thumbnail of a video you have already watched: the picture dimmed, with a small "Watched" label like the
// length badge. It lets clicks through.
Item {
    clip: true
    Rectangle { anchors.fill: parent; color: "#99000000" }
    Rectangle {
        anchors.centerIn: parent
        width: row.implicitWidth + 20
        height: row.implicitHeight + 10
        radius: height / 2
        color: "#cc000000"
        border.width: 1
        border.color: "#44ffffff"
        RowLayout {
            id: row
            anchors.centerIn: parent
            spacing: 6
            Kirigami.Icon { source: "checkmark"; color: "white"; implicitWidth: 16; implicitHeight: 16 }
            Text { text: "Watched"; color: "white"; font.pixelSize: 13; font.weight: Font.DemiBold }
        }
    }
}
