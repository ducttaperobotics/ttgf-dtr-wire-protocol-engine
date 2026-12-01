; blink: flash an LED on pin1 ten times, then stop with it off.
; Each instruction takes 1 clock plus its [delay], so one flash is 16 clocks:
; 8 on, 8 off. X counts the flashes; it holds at most 15, so 16 flashes is the limit.
.program blink
.config pin1                 ; drive pin1 as an output
.init   set pin1, 0          ; LED off before the program starts

    set x, 9                 ; 10 flashes: the loop runs once more than the value in X
loop:
    nop          side 1 [7]  ; LED on,  wait 7 more clocks
    jmp x-- loop side 0 [7]  ; LED off, wait 7 more clocks; go round again until X runs out
done:
    jmp done     side 0      ; finished: stay here with the LED off
