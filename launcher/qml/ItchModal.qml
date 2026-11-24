// itch.io purchase, creator page and version selection dialogs.
import QtQuick

Item {
    id: modal
    property bool shown: false
    readonly property real u: root.u
    readonly property var info: backend.itchModal || ({})
    readonly property bool isOpen: shown && (info.kind || "") !== ""
    visible: isOpen

    ModalBackdrop {
        visible: modal.isOpen
    }

    RoomGlass {
        id: panel
        visible: modal.info.kind !== "versions"
        anchors.centerIn: parent
        width: 1120 * modal.u
        height: Math.max(qr.height, details.height) + 2 * padding

        QrCode {
            id: qr
            objectName: "itchModalQr"
            x: panel.padding
            anchors.verticalCenter: parent.verticalCenter
            width: 380 * modal.u
            height: 380 * modal.u
            qrData: modal.info.qr || ({})
        }

        Column {
            id: details
            x: qr.x + qr.width + panel.padding
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - x - panel.padding
            spacing: 20 * modal.u

            Text {
                objectName: "itchModalTitle"
                width: parent.width
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: modal.info.kind === "purchase"
                      ? ("Get " + (modal.info.title || "this game") + " on itch.io")
                      : (modal.info.title || "itch.io")
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 40 * modal.u
            }

            Text {
                visible: (modal.info.price || "") !== "" && modal.info.kind === "purchase"
                textFormat: Text.PlainText
                text: modal.info.price || ""
                color: Theme.accent
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 34 * modal.u
            }

            Text {
                objectName: "itchModalStatus"
                width: parent.width
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: modal.info.status || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * modal.u
            }

            Text {
                width: parent.width
                elide: Text.ElideRight
                textFormat: Text.PlainText
                text: modal.info.url || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 24 * modal.u
            }
        }
    }

    RoomGlass {
        id: versionsPanel
        visible: modal.info.kind === "versions"
        anchors.centerIn: parent
        width: 1080 * u
        height: heading.height + list.height + 2 * padding + 24 * u

        Text {
            id: heading
            x: versionsPanel.padding
            y: versionsPanel.padding
            text: "Choose a version"
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 40 * modal.u
        }

        ListView {
            id: list
            objectName: "itchVersionList"
            x: versionsPanel.padding / 2
            y: heading.y + heading.height + 24 * modal.u
            width: parent.width - 2 * x
            height: Math.min(count, 5) * 86 * modal.u
            clip: true
            interactive: false
            model: modal.info.versions || []
            currentIndex: modal.info.index || 0
            highlightMoveDuration: 0
            delegate: Item {
                id: choice
                required property var modelData
                required property int index
                width: list.width
                height: 86 * modal.u

                Ringed {
                    anchors.centerIn: parent
                    width: parent.width - versionsPanel.padding
                    height: 70 * modal.u
                    focused: choice.index === list.currentIndex
                    fill: focused ? Theme.focusTint : "transparent"

                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: 22 * modal.u
                        anchors.right: systemLabel.left
                        anchors.rightMargin: 22 * modal.u
                        anchors.verticalCenter: parent.verticalCenter
                        text: choice.modelData.adapter === "web-html5" ? "Play browser version" : ((choice.modelData.archive ? choice.modelData.archive + " / " : "") + choice.modelData.filename)
                        elide: Text.ElideMiddle
                        textFormat: Text.PlainText
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 30 * modal.u
                    }
                    Text {
                        id: systemLabel
                        anchors.right: parent.right
                        anchors.rightMargin: 22 * modal.u
                        anchors.verticalCenter: parent.verticalCenter
                        text: choice.modelData.adapter === "web-html5" ? choice.modelData.filename : choice.modelData.label
                        width: Math.min(implicitWidth, parent.width * 0.35)
                        elide: Text.ElideMiddle
                        textFormat: Text.PlainText
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.pixelSize: 24 * modal.u
                    }
                }
            }
        }
    }

    Hints {
        objectName: "itchModalHints"
        anchors.right: parent.right
        anchors.rightMargin: 120 * modal.u
        y: parent.height - (48 + 56) * modal.u
        hints: backend.hints
    }
}
