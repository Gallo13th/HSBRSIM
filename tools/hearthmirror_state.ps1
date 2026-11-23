param([string]$AssemblyDir = "")
$ErrorActionPreference = "Stop"
if (-not $AssemblyDir) { $AssemblyDir = $env:HSBRSIM_HDT_RIZLING }
if (-not $AssemblyDir) { throw "Set -AssemblyDir or HSBRSIM_HDT_RIZLING to the HDT-Rizling directory" }
Add-Type -Path (Join-Path $AssemblyDir "HearthDb.dll")
[void][Reflection.Assembly]::LoadFrom((Join-Path $AssemblyDir "HearthMirror.dll"))
$r = New-Object HearthMirror.Reflection
$out = [ordered]@{}
try { $out.game_over = [bool]$r.IsGameOver() } catch { $out.game_over = $null }
try { $out.mulligan = [bool]$r.IsMulligan() } catch { $out.mulligan = $null }
try {
    $m = $r.GetMatchInfo()
    if ($null -ne $m) {
        $out.match = [ordered]@{
            local = [string]$m.LocalPlayer.Name
            opponent = [string]$m.OpposingPlayer.Name
            game_type = [int]$m.GameType
            format = [int]$m.FormatType
        }
    }
} catch { $out.match = $null }
try {
    $b = $r.GetBoardState($true)
    if ($null -ne $b) {
        $out.friendly_board = @($b.Friendly.BoardCards | ForEach-Object {
            [ordered]@{ card_id = [string]$_.CardId; position = [int]$_.ZonePosition }
        })
        $out.opponent_board = @($b.Opposing.BoardCards | ForEach-Object {
            [ordered]@{ card_id = [string]$_.CardId; position = [int]$_.ZonePosition }
        })
    }
} catch { }
try {
    $h = $r.GetBattlegroundsHeroOptions()
    $out.hero_options = @($h | ForEach-Object { [ordered]@{ card_id = [string]$_.CardId; name = [string]$_.Name } })
} catch { $out.hero_options = @() }
try {
    $ch = $r.GetCardChoices()
    if ($null -ne $ch) {
        $out.choices = @($ch.Cards | ForEach-Object { [string]$_.Id })
        $out.choices_visible = [bool]$ch.IsVisible
        $out.choices_shop = [bool]$ch.IsShopChoice
    }
} catch { $out.choices = @() }
try {
    $l = $r.GetBattlegroundsLobbyInfo()
    if ($null -ne $l) {
        $out.lobby = @($l.Players | ForEach-Object {
            [ordered]@{ name = [string]$_.Name; hero = [string]$_.HeroCardId }
        })
    }
} catch { }
$out | ConvertTo-Json -Depth 8 -Compress
