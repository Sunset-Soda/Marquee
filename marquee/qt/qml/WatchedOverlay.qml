import QtQuick

// Sits over a thumbnail you have already watched. Deliberately loud: a cycling rainbow, racing stripes and a shouting,
// wobbling, pulsing label. It lets clicks through and only animates while the window is in front.
Item {
    id: ov
    clip: true
    readonly property bool going: visible && Qt.application.state === Qt.ApplicationActive
    property real hue: 0
    property int phrase: 0
    readonly property var phrases: ["WATCHED!!!", "SEEN IT!", "ALREADY DONE", "YOU WATCHED THIS", "NOPE!", "REPEAT?!", "OLD NEWS"]

    NumberAnimation on hue { from: 0; to: 1; duration: 2400; loops: Animation.Infinite; running: ov.going }
    Timer { interval: 650; repeat: true; running: ov.going; onTriggered: ov.phrase = (ov.phrase + 1) % ov.phrases.length }

    Rectangle { anchors.fill: parent; color: Qt.hsla(ov.hue, 1.0, 0.5, 0.82) }

    // diagonal stripes racing across
    Item {
        id: stripes
        width: ov.width * 3
        height: ov.height * 3
        anchors.centerIn: parent
        rotation: -28
        property real shift: 0
        NumberAnimation on shift { from: 0; to: 56; duration: 500; loops: Animation.Infinite; running: ov.going }
        Repeater {
            model: Math.ceil(stripes.width / 28) + 3
            Rectangle {
                required property int index
                x: index * 56 - 112 + stripes.shift
                width: 28
                height: stripes.height
                color: Qt.hsla((ov.hue + 0.5) % 1, 1.0, 0.55, 0.55)
            }
        }
    }

    // a flashing frame
    Rectangle {
        anchors.fill: parent
        color: "transparent"
        border.width: 5
        border.color: flash.on ? "white" : "black"
        QtObject { id: flash; property bool on: false }
        Timer { interval: 180; repeat: true; running: ov.going; onTriggered: flash.on = !flash.on }
    }

    Text {
        id: label
        anchors.centerIn: parent
        width: ov.width * 0.92
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.WordWrap
        text: ov.phrases[ov.phrase]
        font.pixelSize: Math.max(14, ov.width * 0.14)
        font.weight: Font.Black
        font.italic: true
        color: "white"
        style: Text.Outline
        styleColor: "black"
        SequentialAnimation on rotation {
            loops: Animation.Infinite
            running: ov.going
            NumberAnimation { from: -9; to: 9; duration: 260; easing.type: Easing.InOutSine }
            NumberAnimation { from: 9; to: -9; duration: 260; easing.type: Easing.InOutSine }
        }
        SequentialAnimation on scale {
            loops: Animation.Infinite
            running: ov.going
            NumberAnimation { from: 0.88; to: 1.18; duration: 200; easing.type: Easing.OutQuad }
            NumberAnimation { from: 1.18; to: 0.88; duration: 200; easing.type: Easing.InQuad }
        }
    }
}
