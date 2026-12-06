package org.domaurora.halink;

/** Single client, finite direct attempts and a longer background scan. */
final class RetryPolicy {
    private static final long[] DELAYS = {5000, 10000, 20000, 40000, 60000};
    static long delay(int consecutiveFailures) {
        return DELAYS[Math.min(Math.max(0, consecutiveFailures - 1), DELAYS.length - 1)];
    }
    static boolean background(int attempt) {
        return attempt % 2 == 0;
    }
    static long timeout(boolean background) {
        return background ? 120000L : 25000L;
    }
}
