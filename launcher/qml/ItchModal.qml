// QR code modal for "Get on itch.io" (paid/PWYW purchase with live polling)
// and "View on itch.io" (creator attribution page link).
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
}
