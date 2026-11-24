// Connect your itch.io account via QR code (OAuth 2.0 Device Grant / PKCE).
import QtQuick

Fader {
    id: auth
    readonly property real u: root.u
    readonly property var info: backend.itchAuth || ({})
    readonly property string authState: info.state || "idle"
    readonly property real edge: 120 * u

    RoomGlass {
        x: auth.edge - padding
        y: 160 * auth.u - padding
        width: auth.width - 2 * x
        height: 760 * auth.u + 2 * padding
    }

    Text {
        x: auth.edge
        y: 160 * auth.u
        textFormat: Text.PlainText
        text: "Connect your itch.io account"
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 48 * auth.u
        font.letterSpacing: -0.48 * auth.u
    }

    Text {
        x: auth.edge
        y: 226 * auth.u
        width: auth.width - 2 * auth.edge
        textFormat: Text.PlainText
        text: auth.info.profile ? ("Linking to profile: " + auth.info.profile) : ""
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * auth.u
    }

    QrCode {
        objectName: "itchAuthQr"
        x: auth.edge
        y: 300 * auth.u
        width: 420 * auth.u
        height: 420 * auth.u
        qrData: auth.info.qr || ({})
    }

    Column {
        x: auth.edge + 480 * auth.u
        y: 310 * auth.u
        width: auth.width - x - auth.edge
        spacing: 24 * auth.u

        Text {
            objectName: "itchAuthState"
            width: parent.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: auth.authState === "starting" ? "Contacting itch.io..."
                  : auth.authState === "pending" ? "Scan the QR code with your phone to sign in to itch.io."
                  : auth.authState === "authorized" ? "Connected! Returning..."
                  : (auth.info.detail || "Sign-in did not complete. Press A to try again.")
            color: auth.authState === "error" || auth.authState === "denied" || auth.authState === "expired"
                   ? Theme.coral : Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 34 * auth.u
        }

        Text {
            visible: (auth.info.user_code || "") !== ""
            objectName: "itchUserCode"
            textFormat: Text.PlainText
            text: "Code: " + (auth.info.user_code || "")
            color: Theme.accent
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 44 * auth.u
            font.letterSpacing: 3 * auth.u
        }

        Text {
            visible: (auth.info.url || auth.info.verification_uri || "") !== ""
            width: parent.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: (auth.info.method === "pkce" ? "Open on this device: " : "Or visit: ")
                  + (auth.info.url || auth.info.verification_uri || "")
            color: Theme.muted
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 26 * auth.u
        }
    }
}
