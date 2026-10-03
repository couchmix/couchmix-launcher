// A gear, from plain shapes: eight teeth around a ring, for Settings.
import QtQuick

Item {
    id: gear
    property color color: root.cFg
    height: width

    Repeater {  // four bars across, so eight teeth
        model: 4
        delegate: Rectangle {
            required property int index
            x: (gear.width - width) / 2
            width: gear.width * 0.2
            height: gear.height
            radius: width * 0.3
            rotation: index * 45
            antialiasing: true
            color: gear.color
        }
    }
    Rectangle {  // the ring
        anchors.centerIn: parent
        width: gear.width * 0.74
        height: width
        radius: width / 2
        color: gear.color
    }
    Rectangle {  // the hole
        anchors.centerIn: parent
        width: gear.width * 0.3
        height: width
        radius: width / 2
        color: root.cPanel
    }
}
