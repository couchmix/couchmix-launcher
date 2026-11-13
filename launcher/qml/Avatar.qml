// A profile's avatar (milestone 017): a circle in its colour with its
// name's first letter, in the ink that colour's covers have their titles
// in. Without a colour (a supervisor from before profiles) it's the
// mockups' avatar: the panel's raised2, the text's colour.
import QtQuick

Rectangle {
    id: av
    property string initial
    property color fill: Theme.raised2
    property color ink: Theme.text
    property real letter: 0.5  // the letter's size, of the circle's

    radius: width / 2
    height: width
    color: fill

    Text {
        objectName: "avatarInitial"
        anchors.centerIn: parent
        textFormat: Text.PlainText
        text: av.initial
        color: av.ink
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: av.width * av.letter
    }
}
