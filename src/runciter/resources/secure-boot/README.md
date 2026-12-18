# Microsoft Secure Boot certificates

Public X.509 certificates used to enroll Secure Boot keys into a VM's OVMF
variable store (`runciter.core.secureboot`). These are public keys, not
secrets; they are redistributed by many operating systems and VM managers.

| File | Subject | Source |
|---|---|---|
| `MicrosoftWindowsProductionPCA2011.der` | Microsoft Windows Production PCA 2011 | https://go.microsoft.com/fwlink/?LinkId=321192 |
| `MicrosoftCorporationKEKCA2011.der` | Microsoft Corporation KEK CA 2011 | https://go.microsoft.com/fwlink/?LinkId=321185 |
| `MicrosoftCorporationUEFICA2011.der` | Microsoft Corporation UEFI CA 2011 | https://go.microsoft.com/fwlink/?LinkId=321194 |
| `WindowsUEFICA2023.der` | Windows UEFI CA 2023 | https://go.microsoft.com/fwlink/?linkid=2239776 |

Downloaded 2026-12-18. sha256:

```
a1117f516a32cefcba3f2d1ace10a87972fd6bbe8fe0d0b996e09e65d802a503  MicrosoftCorporationKEKCA2011.der
48e99b991f57fc52f76149599bff0a58c47154229b9f8d603ac40d3500248507  MicrosoftCorporationUEFICA2011.der
e8e95f0733a55e8bad7be0a1413ee23c51fcea64b3c8fa6a786935fddcc71961  MicrosoftWindowsProductionPCA2011.der
076f1fea90ac29155ebf77c17682f75f1fdd1be196da302dc8461e350a9ae330  WindowsUEFICA2023.der
```

Enrollment writes:

- `PK` = Windows Production PCA 2011
- `KEK` = Microsoft Corporation KEK CA 2011
- `db` = Windows Production PCA 2011, Microsoft Corporation UEFI CA 2011,
  Windows UEFI CA 2023
