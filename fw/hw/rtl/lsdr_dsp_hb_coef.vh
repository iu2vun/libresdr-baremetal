// generato da tools/gen_hb_coef.py - semibanda 47 tap, Q2.16. HBC(j) = h[2j], j = 0..11
function signed [17:0] hbc(input integer j);
    case (j)
        0: hbc = -13;
        1: hbc = 38;
        2: hbc = -89;
        3: hbc = 179;
        4: hbc = -327;
        5: hbc = 557;
        6: hbc = -904;
        7: hbc = 1423;
        8: hbc = -2227;
        9: hbc = 3601;
        10: hbc = -6597;
        11: hbc = 20739;
        default: hbc = 0;
    endcase
endfunction
