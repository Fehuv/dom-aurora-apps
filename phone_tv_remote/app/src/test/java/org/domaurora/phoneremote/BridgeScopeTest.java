package org.domaurora.phoneremote;
import org.junit.Test;
import static org.junit.Assert.*;
public class BridgeScopeTest {
    @Test public void restrictsOriginAndExactDashboardPath(){
        BridgeScope b=BridgeScope.parse("http://192.168.1.10:8123");
        assertNotNull(b);
        assertTrue(b.dashboard("http://192.168.1.10:8123/aurora-palace-lab/demo"));
        assertTrue(b.dashboard("http://192.168.1.10:8123/grafinia-palace/home"));
        assertFalse(b.dashboard("http://192.168.1.10:8123/auth/authorize"));
        assertFalse(b.dashboard("http://192.168.1.10:8123/aurora-palace-lab/demo/extra"));
        assertFalse(b.dashboard("http://192.168.1.10:8124/aurora-palace-lab/demo"));
        assertFalse(b.sameOrigin("http://user@192.168.1.10:8123/"));
    }
    @Test public void rejectsUnsafeServerSettings(){
        assertNull(BridgeScope.parse("http://example.org"));
        assertNull(BridgeScope.parse("file:///data/local"));
        assertNull(BridgeScope.parse("https://example.org/?token=test"));
        assertNull(BridgeScope.parse("https://a@b.example"));
        assertEquals("https://example.org",BridgeScope.parse("https://EXAMPLE.org:443/").origin);
    }
}
