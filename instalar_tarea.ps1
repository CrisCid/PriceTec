# Registra PriceTec en el Programador de tareas de Windows (se ejecuta oculto cada N minutos).
# Uso:  .\instalar_tarea.ps1            -> instala / actualiza
#       .\instalar_tarea.ps1 -Quitar    -> elimina la tarea
param([switch]$Quitar)

$nombre = "PriceTec - alertas SoloTodo"

if ($Quitar) {
    Unregister-ScheduledTask -TaskName $nombre -Confirm:$false
    Write-Host "Tarea eliminada."
    return
}

$carpeta = $PSScriptRoot
$config = Get-Content (Join-Path $carpeta "config.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$minutos = [int]$config.intervalo_minutos
if ($minutos -lt 5) { $minutos = 5 }

$python = (Get-Command python).Source
$pythonw = Join-Path (Split-Path $python) "pythonw.exe"
if (-not (Test-Path $pythonw)) { $pythonw = $python }

$accion = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$carpeta\pricetec.py`"" -WorkingDirectory $carpeta
$repeticion = (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes $minutos)).Repetition
# 1) Desde ahora, cada N minutos.
$porHorario = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $minutos)
# 2) Al encender el PC e iniciar sesión (1 minuto después, para que haya internet), y luego cada N minutos.
$alIniciar = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$alIniciar.Delay = "PT1M"
$alIniciar.Repetition = $repeticion
$disparador = @($porHorario, $alIniciar)
$ajustes = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $nombre -Action $accion -Trigger $disparador -Settings $ajustes `
    -Description "Revisa precios de secciones de SoloTodo y muestra notificaciones" -Force | Out-Null

Write-Host "Tarea '$nombre' registrada: cada $minutos minutos con $pythonw"
