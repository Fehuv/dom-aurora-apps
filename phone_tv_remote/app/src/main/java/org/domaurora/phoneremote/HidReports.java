package org.domaurora.phoneremote;

/** Same report layout and TV usages as the existing Aurora HID profile. */
final class HidReports {
    static final int KEYBOARD = 1, CONSUMER = 2;
    static final byte[] DESCRIPTOR = hex(
        "05 01 09 06 A1 01 85 01 05 07 19 E0 29 E7 15 00 25 01 75 01 95 08 81 02 " +
        "95 01 75 08 81 01 95 06 75 08 15 00 25 65 05 07 19 00 29 65 81 00 " +
        "05 08 19 01 29 05 15 00 25 01 75 01 95 05 91 02 95 01 75 03 91 01 C0 " +
        "05 0C 09 01 A1 01 85 02 15 00 26 FF 03 19 00 2A FF 03 75 10 95 01 81 00 C0"
    );
    enum Key {
        UP(KEYBOARD, 0x52), DOWN(KEYBOARD, 0x51), LEFT(KEYBOARD, 0x50),
        RIGHT(KEYBOARD, 0x4F), OK(CONSUMER, 0x41),
        ENTER(KEYBOARD, 0x28), BACK(CONSUMER, 0x224),
        HOME(CONSUMER, 0x223), MENU(CONSUMER, 0x40),
        LOUDER(CONSUMER, 0xE9), QUIETER(CONSUMER, 0xEA),
        MUTE(CONSUMER, 0xE2), PLAY(CONSUMER, 0xCD), NEXT(CONSUMER, 0xB5), PREVIOUS(CONSUMER, 0xB6);
        final int id, usage;
        Key(int id, int usage) { this.id = id; this.usage = usage; }
        byte[] down() {
            byte[] data = up();
            if (id == KEYBOARD) data[2] = (byte) usage;
            else { data[0] = (byte) usage; data[1] = (byte) (usage >>> 8); }
            return data;
        }
        byte[] up() { return new byte[id == KEYBOARD ? 8 : 2]; }
    }
    private static byte[] hex(String s) {
        String[] parts = s.split(" ");
        byte[] b = new byte[parts.length];
        for (int i = 0; i < parts.length; i++) b[i] = (byte) Integer.parseInt(parts[i], 16);
        return b;
    }
}
