(* Optional offline sample. CODESYS structured text for the chiller / ATS / generator permissive. *)

IF EPO_OK AND CRAH_Airflow_OK AND ATS_On_Utility AND NOT Gen_Run_Latch THEN
  Chiller_Permissive := TRUE;
ELSE
  Chiller_Permissive := FALSE;
END_IF;

IF Chiller_Permissive AND Chilled_Water_Flow_OK AND Source_Stable THEN
  Chiller_Ready := TRUE;
ELSE
  Chiller_Ready := FALSE;
END_IF;

IF Chiller_Ready AND Chiller_Start_Cmd THEN
  Chiller_Run_Cmd := TRUE;
ELSE
  Chiller_Run_Cmd := FALSE;
END_IF;

IF Generator_Running THEN
  Gen_Run_Latch := TRUE;
END_IF;

IF ATS_On_Utility AND Gen_Reset_PB THEN
  Gen_Run_Latch := FALSE;
END_IF;

IF Chiller_Permissive THEN
  Source_Stable_DN := TRUE;
ELSE
  Source_Stable_DN := FALSE;
END_IF;

IF Source_Stable_DN THEN
  Source_Stable := TRUE;
ELSE
  Source_Stable := FALSE;
END_IF;
