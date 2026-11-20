#requires -Version 5.1
param([switch]$Confirmar)
$name='InstagramStoriesPessoal'
if (-not $Confirmar) { Write-Host "Nada alterado. Para remover, execute: .\scripts\remover_agendamento.ps1 -Confirmar"; exit 0 }
if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction Stop
    Write-Host "Tarefa $name removida. Videos, historico e credenciais locais foram mantidos."
} else { Write-Host 'A tarefa nao existe.' }
