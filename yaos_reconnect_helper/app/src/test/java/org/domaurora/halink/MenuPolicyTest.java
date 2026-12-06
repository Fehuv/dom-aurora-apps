package org.domaurora.halink;

import org.junit.Test;
import java.util.List;
import static org.junit.Assert.*;

public class MenuPolicyTest {
    @Test public void exactObservedScreens() {
        assertEquals(MenuPolicy.Screen.LIST, MenuPolicy.screen(List.of(
            "Пульты и аксессуары", "Подключить пульт", "Добавить устройство",
            "Yandex Remote 3", "Home Assistant")));
        assertEquals(MenuPolicy.Screen.DEVICE, MenuPolicy.screen(List.of(
            "Home Assistant", "Подключить", "Переименовать", "Удалить")));
        assertEquals(MenuPolicy.Screen.CONNECTED, MenuPolicy.screen(List.of(
            "Home Assistant", "Отключить", "Переименовать", "Удалить")));
    }
    @Test public void rejectsWrongScreenAndUnsafeRows() {
        assertEquals(MenuPolicy.Screen.UNKNOWN, MenuPolicy.screen(List.of("Home Assistant", "Удалить")));
        assertEquals(MenuPolicy.Screen.UNKNOWN, MenuPolicy.screen(List.of(
            "Пульты и аксессуары", "Добавить устройство", "Home Assistant Link")));
        assertFalse(MenuPolicy.safeRow(List.of("Подключить", "Удалить"), "Подключить"));
        assertFalse(MenuPolicy.safeRow(List.of("Подключить пульт"), "Подключить"));
        assertFalse(MenuPolicy.safeRow(List.of("Home Assistant", "Yandex Remote 3"), "Home Assistant"));
        assertTrue(MenuPolicy.safeRow(List.of("Подключить"), "Подключить"));
        assertTrue(MenuPolicy.safeRow(List.of("Home Assistant", "Подключено"), "Home Assistant"));
    }
}
