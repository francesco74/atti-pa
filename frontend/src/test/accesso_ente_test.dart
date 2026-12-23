import 'dart:convert';

import 'package:atti_pa/api/api_client.dart';
import 'package:atti_pa/ui/admin/ente_accesso.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';

/// Accesso con Active Directory: l'opzione per chi non è in nessun gruppo è spenta se l'ente
/// non l'ha mai salvata, e si salva con il resto della configurazione.
void main() {
  testWidgets('accesso anche a chi non è in nessun gruppo', (tester) async {
    tester.view.physicalSize = const Size(1200, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    Map<String, dynamic>? salvato;
    final client = MockClient((r) async {
      if (r.method == 'PUT') salvato = jsonDecode(r.body) as Map<String, dynamic>;
      return http.Response(
        jsonEncode({
          'accesso_locale': true,
          'ldap': {
            'url': 'ldaps://dc.prova.local',
            'dominio': 'prova.local',
            'base_dn': 'DC=prova,DC=local',
            'gruppi': {'REDATTORE': 'Redattori'},
          },
          'gruppi_predefiniti': {'REDATTORE': 'ATTI-PA-Redattori'},
          'ruoli': ['REDATTORE'],
        }),
        200,
        headers: {'content-type': 'application/json'},
      );
    });
    await tester.pumpWidget(
      Provider<ApiClient>.value(
        value: ApiClient('http://prova', client: client),
        child: const MaterialApp(home: Scaffold(body: AccessoEntePage())),
      ),
    );
    await tester.pumpAndSettle();

    final opzione = find.widgetWithText(SwitchListTile, 'Consenti l\'accesso anche a chi non è in nessun gruppo');
    expect(tester.widget<SwitchListTile>(opzione).value, isFalse);
    await tester.tap(opzione);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Salva'));
    await tester.pumpAndSettle();
    expect((salvato!['ldap'] as Map)['senza_gruppi'], isTrue);
    expect((salvato!['ldap'] as Map)['gruppi'], {'REDATTORE': 'Redattori'});
  });
}
