package org.domaurora.phoneremote;
import org.junit.Test;
import static org.junit.Assert.*;
public class HidReportsTest {
    @Test public void keyboardAndConsumerReports(){
        assertArrayEquals(new byte[]{0,0,0x52,0,0,0,0,0},HidReports.Key.UP.down());
        assertArrayEquals(new byte[8],HidReports.Key.UP.up());
        assertArrayEquals(new byte[]{0x24,0x02},HidReports.Key.BACK.down());
        assertArrayEquals(new byte[]{0x41,0},HidReports.Key.OK.down());
        assertArrayEquals(new byte[2],HidReports.Key.OK.up());
        assertEquals(1,HidReports.Key.RIGHT.id);
        assertEquals(2,HidReports.Key.LOUDER.id);
    }
}
