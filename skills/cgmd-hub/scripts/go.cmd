@echo off
REM ===========================================================================
REM  go.cmd - decode the embedded deploy script, then run it
REM
REM  Why: curl on this machine fails with
REM      schannel: CRYPT_E_REVOCATION_OFFLINE (0x80092013)
REM  Windows rejects the certificate because it cannot reach the revocation
REM  server.  So the deploy script is embedded below as Base64 and written out
REM  with certutil, which ships with Windows.  No download, no PowerShell.
REM
REM  Usage:  go.cmd
REM ===========================================================================
setlocal EnableDelayedExpansion
set "DIR=%~dp0"
set "B64=%DIR%_b64.txt"
set "TMP=%DIR%_dec.tmp"
set "OUT=%DIR%deploy_all.cmd"

echo [1/3] extracting payload from this file
if exist "%B64%" del /q "%B64%"
if exist "%TMP%" del /q "%TMP%"
for /f "usebackq tokens=1,* delims=|" %%a in (`findstr /b /c:"::B64|" "%~f0"`) do @echo(%%b>>"%B64%"
if not exist "%B64%" (
  echo FAILED: payload not found in this file.
  pause
  exit /b 1
)

echo [2/3] decoding
certutil -decode "%B64%" "%TMP%" >nul 2>&1
if errorlevel 1 (
  echo FAILED: certutil could not decode the payload.
  pause
  exit /b 1
)
move /y "%TMP%" "%OUT%" >nul
if not exist "%OUT%" (
  echo FAILED: decoded file is missing.
  pause
  exit /b 1
)
del /q "%B64%" >nul 2>&1

echo [3/3] running deploy
echo.
call "%OUT%"
set "RC=%ERRORLEVEL%"
exit /b %RC%

::B64|QGVjaG8gb2ZmDQpSRU0gPT09PT09PT09PT09PT09PT09PT09PT09PT09PT09
::B64|PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09
::B64|DQpSRU0gIGRlcGxveV9hbGwuY21kIC0gZmluZCBhIFB5dGhvbiAzLCB0aGVu
::B64|IGhhbmQgb3ZlciB0byBkZXBsb3lfY29taWMucHkNClJFTQ0KUkVNICBBbGwg
::B64|ZGVwbG95bWVudCBsb2dpYyBsaXZlcyBpbiBkZXBsb3lfY29taWMucHkuICBJ
::B64|dCBpcyBQeXRob24gYmVjYXVzZSB0aGF0DQpSRU0gIGlzIHRoZSBvbmUgbGFu
::B64|Z3VhZ2UgdGhpcyBwcm9qZWN0IGNhbiBhY3R1YWxseSBleGVjdXRlIGFuZCB0
::B64|ZXN0IGJlZm9yZSB0aGUNClJFTSAgb3BlcmF0b3IgcnVucyBpdDsgdGhlIGJh
::B64|dGNoIHZlcnNpb25zIGNvdWxkIG5vdCBiZSwgYW5kIGV2ZXJ5IGJ1ZyBpbiB0
::B64|aGVtDQpSRU0gIGNvc3QgYSByb3VuZCB0cmlwIG9uIHRoZSByZWFsIG1hY2hp
::B64|bmUuDQpSRU0NClJFTSAgVGhpcyBmaWxlIHRoZXJlZm9yZSBkb2VzIGV4YWN0
::B64|bHkgb25lIHRoaW5nOiBsb2NhdGUgYSByZWFsIFB5dGhvbiAzLg0KUkVNICBw
::B64|eXRob24uZXhlIG9uIHRoaXMgYm94IGlzIDIuNywgc28gdGhlIHZlcnNpb24g
::B64|aXMgY2hlY2tlZCwgbm90IGFzc3VtZWQuDQpSRU0gPT09PT09PT09PT09PT09
::B64|PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09
::B64|PT09PT09PT09PT09PT09DQpzZXRsb2NhbCBFbmFibGVEZWxheWVkRXhwYW5z
::B64|aW9uDQpzZXQgIkRJUj0lfmRwMCINCg0KZWNobyBbMS8zXSBsb2NhdGluZyBh
::B64|IFB5dGhvbiAzDQpzZXQgIlBZPSINCnNldCAiUFlWRVI9Ig0KY2FsbCA6dHJ5
::B64|ICJweSAtMyINCmlmIG5vdCBkZWZpbmVkIFBZIGNhbGwgOnRyeSAicHl0aG9u
::B64|MyINCmlmIG5vdCBkZWZpbmVkIFBZIGNhbGwgOnRyeSAicHl0aG9uIg0KaWYg
::B64|bm90IGRlZmluZWQgUFkgY2FsbCA6dHJ5ICJweSINCmlmIG5vdCBkZWZpbmVk
::B64|IFBZICgNCiAgZWNoby4NCiAgZWNobyBObyBQeXRob24gMyBvbiB0aGlzIG1h
::B64|Y2hpbmUgXihweXRob24uZXhlIGhlcmUgaXMgMi43XikuDQogIGVjaG8gSW5z
::B64|dGFsbCBQeXRob24gMy4xMCsgZnJvbSBweXRob24ub3JnIGFuZCB0aWNrICJB
::B64|ZGQgcHl0aG9uLmV4ZSB0byBQQVRIIiwNCiAgZWNobyB0aGVuIHJ1biB0aGlz
::B64|IGZpbGUgYWdhaW4uICBWZXJpZnkgZmlyc3Qgd2l0aDogIHB5IC0zIC0tdmVy
::B64|c2lvbg0KICBwYXVzZQ0KICBleGl0IC9iIDINCikNCmVjaG8gICAgICAgdXNp
::B64|bmcgWyFQWSFdIHZlcnNpb24gIVBZVkVSIQ0KDQplY2hvIFsyLzNdIGNoZWNr
::B64|aW5nIHRoZSBkZXBsb3kgc2NyaXB0IGlzIG5leHQgdG8gdGhpcyBmaWxlDQpp
::B64|ZiBub3QgZXhpc3QgIiVESVIlZGVwbG95X2NvbWljLnB5IiAoDQogIGVjaG8u
::B64|DQogIGVjaG8gZGVwbG95X2NvbWljLnB5IGlzIG1pc3NpbmcgZnJvbSAlRElS
::B64|JQ0KICBlY2hvIEV4dHJhY3QgdGhlIHdob2xlIGFyY2hpdmUsIG5vdCBqdXN0
::B64|IHRoaXMgLmNtZCBmaWxlLg0KICBwYXVzZQ0KICBleGl0IC9iIDINCikNCg0K
::B64|ZWNobyBbMy8zXSBydW5uaW5nIHRoZSBkZXBsb3kNCmVjaG8uDQolUFklICIl
::B64|RElSJWRlcGxveV9jb21pYy5weSIgLS1yb290IEY6XGFwcHMNCnNldCAiUkM9
::B64|JUVSUk9STEVWRUwlIg0KZWNoby4NCmVjaG8gZGVwbG95IGV4aXQgY29kZTog
::B64|JVJDJQ0KaWYgbm90ICIlUkMlIj09IjAiICgNCiAgZWNoby4NCiAgZWNobyBU
::B64|aGUgcmVhc29uIGlzIHByaW50ZWQgYWJvdmUsIGFuZCBhbHNvIHdyaXR0ZW4g
::B64|dG8gRjpcYXBwc1xfcmVjZWlwdC5qc29uDQopDQpwYXVzZQ0KZXhpdCAvYiAl
::B64|UkMlDQoNCjp0cnkNCnNldCAiQ0FORD0lfjEiDQpzZXQgIlZUPSINCmZvciAv
::B64|ZiAiZGVsaW1zPSIgJSV2IGluICgnJUNBTkQlIC1jICJpbXBvcnQgc3lzO3By
::B64|aW50KHN5cy52ZXJzaW9uLnNwbGl0KClbMF0pIiAyXj5udWwnKSBkbyBzZXQg
::B64|IlZUPSUldiINCmlmIG5vdCBkZWZpbmVkIFZUIGdvdG8gOmVvZg0KZm9yIC9m
::B64|ICJ0b2tlbnM9MSBkZWxpbXM9LiIgJSVtIGluICgiIVZUISIpIGRvIHNldCAi
::B64|TUFKPSUlbSINCmlmICIhTUFKISI9PSIzIiAoDQogIHNldCAiUFk9JUNBTkQl
::B64|Ig0KICBzZXQgIlBZVkVSPSFWVCEiDQopDQpnb3RvIDplb2YNCg==
