package com.bestspace.vault.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ClipClearTest {
    @Test fun autoClearOnLocksOnlyClipboardThisAppTouched() {
        assertTrue(VaultModel.shouldClearClipboard(autoClear = true, force = false, clipOurs = true))
        assertFalse(VaultModel.shouldClearClipboard(autoClear = true, force = false, clipOurs = false))
    }

    @Test fun autoClearOffSkipsLockClear() {
        assertFalse(VaultModel.shouldClearClipboard(autoClear = false, force = false, clipOurs = true))
        assertFalse(VaultModel.shouldClearClipboard(autoClear = false, force = false, clipOurs = false))
    }

    @Test fun manualClearStillRunsWhenAutoClearIsOff() {
        assertTrue(VaultModel.shouldClearClipboard(autoClear = false, force = true, clipOurs = false))
        assertTrue(VaultModel.shouldClearClipboard(autoClear = false, force = true, clipOurs = true))
        assertTrue(VaultModel.shouldClearClipboard(autoClear = true, force = true, clipOurs = false))
    }
}
