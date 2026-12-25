package com.manhwatranslator.core

import org.junit.Assert.assertEquals
import org.junit.Test

class EnhanceTest {
    @Test
    fun fixCapsArtifactsFixesStrayGlZeroOneInAllCapsBubbles() {
        assertEquals(
            "THIS IS GOING TO BE TOUCH...",
            Enhance.fixCapsArtifacts("THIg lg GOING TO BE TOUCH..."),
        )
        assertEquals(
            "I'M FINE, I WON LV10 AT 1ST TRY!",
            Enhance.fixCapsArtifacts("l'M F1NE, l W0N LV10 AT 1ST TRY!"),
        )
    }

    @Test
    fun fixCapsArtifactsPreservesUrlsMixedCaseNumbersAndNonLatin() {
        assertEquals("OOTL.moe", Enhance.fixCapsArtifacts("OOTL.moe"))
        assertEquals(
            "THIS IS AT OOTL.moe OR https://SITE.COM/lg RIGHT NOW!",
            Enhance.fixCapsArtifacts("THIg IS AT OOTL.moe OR https://SITE.COM/lg RIGHT NOW!"),
        )
        assertEquals(
            "This is going to be tough.",
            Enhance.fixCapsArtifacts("This is going to be tough."),
        )
        assertEquals(
            "THIS McDONALD'S iOS PhD 100% HP0 S1!",
            Enhance.fixCapsArtifacts("THIg McDONALD'S iOS PhD 100% HP0 S1!"),
        )
        assertEquals("안녕", Enhance.fixCapsArtifacts("안녕"))
        assertEquals("", Enhance.fixCapsArtifacts(""))
    }
}
