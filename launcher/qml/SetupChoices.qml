import QtQuick

Fader {
    id: tv

    readonly property real u: root.u
    required property var info
    required property string elementName
    property bool vertical: false
    readonly property var buttons: info.buttons || []

    TaskPane {
        objectName: tv.elementName + "Page"

        Item {
            width: parent.width
            height: 70.4 * tv.u
            Text {
                objectName: tv.elementName + "Title"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: tv.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * tv.u
                font.letterSpacing: -0.64 * tv.u
            }
        }

        Item { width: 1; height: 24 * tv.u }

        Item {
            width: parent.width
            height: line.lineCount * 44.8 * tv.u
            FontMetrics {
                id: fm
                font: line.font
            }
            Text {
                id: line
                objectName: tv.elementName + "Line"
                anchors.horizontalCenter: parent.horizontalCenter
                y: (44.8 * tv.u - fm.height) / 2
                width: Theme.balanced(text, 820 * tv.u, fm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 44.8 * tv.u
                textFormat: Text.PlainText
                text: tv.info.line || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * tv.u
            }
        }

        Item { width: 1; height: 72 * tv.u }

        Text {
            visible: text !== ""
            anchors.horizontalCenter: parent.horizontalCenter
            text: tv.info.drive || ""
            textFormat: Text.PlainText
            color: Theme.text
            font.family: Theme.sans
            font.pixelSize: 32 * tv.u
        }
        Text {
            visible: tv.info.progress >= 0
            textFormat: Text.PlainText
            anchors.horizontalCenter: parent.horizontalCenter
            text: visible ? Math.round(tv.info.progress) + "%" : ""
            color: Theme.text
            font.pixelSize: 36 * tv.u
        }
        Grid {
            columns: tv.vertical ? 1 : 2
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 24 * tv.u
            Repeater {
                model: tv.buttons
                delegate: Ringed {
                    required property int index
                    required property var modelData
                    objectName: tv.elementName + "Button"
                    width: (tv.vertical ? 660 : 380) * tv.u
                    height: 84 * tv.u
                    focused: !root.modalOpen && index === (tv.info.focus || 0)
                    fill: focused ? Theme.focusTint : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * tv.u
                    }
                }
            }
        }
    }
}
