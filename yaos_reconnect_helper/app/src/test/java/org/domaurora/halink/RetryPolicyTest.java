package org.domaurora.halink;

import org.junit.Test;
import static org.junit.Assert.*;

public class RetryPolicyTest {
    @Test public void cappedRetries() {
        assertEquals(5000, RetryPolicy.delay(0));
        assertEquals(5000, RetryPolicy.delay(1));
        assertEquals(10000, RetryPolicy.delay(2));
        assertEquals(40000, RetryPolicy.delay(4));
        assertEquals(60000, RetryPolicy.delay(5));
        assertEquals(60000, RetryPolicy.delay(1000));
    }
    @Test public void alternatingAttempts() {
        assertFalse(RetryPolicy.background(1));
        assertTrue(RetryPolicy.background(2));
        assertFalse(RetryPolicy.background(3));
        assertEquals(25000, RetryPolicy.timeout(false));
        assertEquals(120000, RetryPolicy.timeout(true));
    }
}
