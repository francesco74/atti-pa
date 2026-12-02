import 'dart:async';

import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:pointer_interceptor/pointer_interceptor.dart';

import '../../util/scelta_file.dart';
import '../comuni.dart';
import '../trasparenza/browser.dart';
import '../trasparenza/widgets/editor_documento.dart';

const _base = '/api/v1/trasparenza/modello-verbale';

/// Modello del verbale di validazione della trasparenza proprio dell'ente: si importa da un
/// documento Word o ODT, si ritocca nell'editor e si salva; senza, vale quello predefinito.
///
/// Salvataggio: il primo è esplicito (un modello importato va controllato, e ritoccare il
/// predefinito non deve creare per sbaglio il modello dell'ente); poi, come nei risultati
/// della trasparenza, ogni modifica si salva da sola poco dopo l'ultima battitura.
///
/// L'editor è un iframe: i dialog che gli si sovrappongono sono avvolti in un
/// PointerInterceptor, altrimenti i clic finirebbero all'iframe.
///
/// Modifiche non salvate: la scheda resta in vita passando alle altre schede
/// dell'amministrazione; cambiando voce del menu o uscendo la schermata principale salva
/// quelle in attesa ([salvaModifiche]) e chiede conferma se ne restano
/// ([modificheNonSalvate]); chiudendo o ricaricando la pagina avvisa il browser.
class VerbaleTrasparenzaPage extends StatefulWidget {
  const VerbaleTrasparenzaPage({super.key});

  /// Impostata dalla scheda aperta: dice se il modello ha modifiche non salvate.
  static bool Function()? modificheNonSalvate;

  /// Impostata dalla scheda aperta: salva subito le modifiche in attesa, se il salvataggio è
  /// automatico. True se non resta nulla da salvare.
  static Future<bool> Function()? salvaModifiche;

  @override
  State<VerbaleTrasparenzaPage> createState() => _VerbaleTrasparenzaPageState();
}

class _VerbaleTrasparenzaPageState extends State<VerbaleTrasparenzaPage> with AutomaticKeepAliveClientMixin {
  static const _attesaSalvataggio = Duration(seconds: 3);

  late Future<Map<String, dynamic>> _stato;
  final _editor = ControlloEditor();
  Key _chiaveEditor = UniqueKey();
  String _html = '';
  bool _personalizzato = false;
  Map<String, dynamic> _segnaposto = {};
  // Contenuto appena caricato nell'editor (già normalizzato): riferimento per le modifiche.
  String? _riferimento;
  bool _modificato = false;
  // Importato da un documento e non ancora salvato.
  bool _importato = false;
  bool _occupato = false;
  // Salvataggio automatico: versione delle modifiche (chi scrive mentre si salva lascia
  // qualcosa da salvare), timer, stato.
  int _versioneModifiche = 0;
  Timer? _timerSalvataggio;
  bool _salvataggioInCorso = false;
  bool _erroreSalvataggio = false;
  DateTime? _salvatoIl;
  late final void Function() _togliAvviso;

  @override
  bool get wantKeepAlive => true;

  /// Il modello è già quello dell'ente: le modifiche si salvano da sole.
  bool get _automatico => _personalizzato && !_importato;

  bool _nonSalvato() => _modificato;

  @override
  void initState() {
    super.initState();
    VerbaleTrasparenzaPage.modificheNonSalvate = _nonSalvato;
    VerbaleTrasparenzaPage.salvaModifiche = _salvaAutomatico;
    _togliAvviso = avvisoUscita(_nonSalvato);
    _carica();
  }

  @override
  void dispose() {
    if (VerbaleTrasparenzaPage.modificheNonSalvate == _nonSalvato) {
      VerbaleTrasparenzaPage.modificheNonSalvate = null;
      VerbaleTrasparenzaPage.salvaModifiche = null;
    }
    _timerSalvataggio?.cancel();
    _togliAvviso();
    super.dispose();
  }

  void _carica() {
    setState(() {
      _stato = apiDi(context).get(_base).then((v) {
        final m = v as Map<String, dynamic>;
        _mostra(m['html'] as String, importato: false);
        _personalizzato = m['personalizzato'] == true;
        _segnaposto = (m['segnaposto'] as Map).cast<String, dynamic>();
        return m;
      });
    });
  }

  /// Apre [html] nell'editor (l'editor legge il contenuto solo all'avvio: si ricrea).
  void _mostra(String html, {required bool importato}) {
    _timerSalvataggio?.cancel();
    _html = html;
    _chiaveEditor = UniqueKey();
    _riferimento = null;
    _importato = importato;
    _modificato = importato;
    _erroreSalvataggio = false;
    _salvatoIl = null;
  }

  Future<void> _esegui(Future<void> Function() azione) async {
    setState(() => _occupato = true);
    try {
      await azione();
    } catch (e) {
      if (mounted) mostraErrore(context, e);
    } finally {
      if (mounted) setState(() => _occupato = false);
    }
  }

  Future<void> _importa() async {
    await _salvaAutomatico();
    if (!mounted) return;
    if (_modificato &&
        !await conferma(context, 'Importare un altro modello?', 'Le modifiche non salvate andranno perse.')) {
      return;
    }
    final file = await scegliFile(['docx', 'doc', 'odt', 'rtf']);
    if (file == null || !mounted) return;
    await _esegui(() async {
      final r = await apiDi(context).postMultipart('$_base/importa',
          campi: {}, campoFile: 'file', bytes: file.bytes, nomeFile: file.name) as Map;
      if (!mounted) return;
      setState(() => _mostra(r['html'] as String, importato: true));
      mostraMessaggio(context, 'Modello importato: controllalo e salvalo');
    });
  }

  /// Primo salvataggio, esplicito: da qui in poi il modello è dell'ente e si salva da solo.
  Future<void> _salva() => _esegui(() async {
        final versione = _versioneModifiche;
        final html = await _editor.testo();
        if (!mounted) return;
        await apiDi(context).put(_base, {'html': html});
        if (!mounted) return;
        setState(() {
          _riferimento = html;
          _importato = false;
          _personalizzato = true;
          _salvatoIl = DateTime.now();
          if (_versioneModifiche == versione) _modificato = false;
        });
        if (_modificato) _programmaSalvataggio();
        mostraMessaggio(context, 'Modello del verbale salvato: d\'ora in poi le modifiche si salvano da sole');
      });

  void _programmaSalvataggio() {
    _timerSalvataggio?.cancel();
    _timerSalvataggio = Timer(_attesaSalvataggio, _salvaAutomatico);
  }

  /// Salva le modifiche del modello dell'ente, senza chiedere nulla. True se non resta
  /// niente da salvare (un modello importato o il predefinito ritoccato restano da salvare
  /// con il pulsante).
  Future<bool> _salvaAutomatico() async {
    _timerSalvataggio?.cancel();
    while (_salvataggioInCorso) {
      await Future<void>.delayed(const Duration(milliseconds: 100));
    }
    if (!_automatico || !_modificato || !mounted) return !_modificato;
    final versione = _versioneModifiche;
    setState(() => _salvataggioInCorso = true);
    try {
      final html = await _editor.testo();
      if (!mounted) return true;
      await apiDi(context).put(_base, {'html': html});
      if (!mounted) return true;
      setState(() {
        _riferimento = html;
        _erroreSalvataggio = false;
        _salvatoIl = DateTime.now();
        // Se l'utente ha scritto durante il salvataggio, resta da salvare.
        if (_versioneModifiche == versione) _modificato = false;
      });
      if (_modificato) _programmaSalvataggio();
      return !_modificato;
    } catch (e) {
      if (mounted) setState(() => _erroreSalvataggio = true);
      return false;
    } finally {
      if (mounted) setState(() => _salvataggioInCorso = false);
    }
  }

  Future<void> _ripristina() async {
    if (!await conferma(context, 'Tornare al modello predefinito?',
        'Il modello dell\'ente sarà cancellato e i nuovi verbali useranno quello predefinito.')) {
      return;
    }
    if (!mounted) return;
    _timerSalvataggio?.cancel();
    while (_salvataggioInCorso) {
      await Future<void>.delayed(const Duration(milliseconds: 100));
    }
    if (!mounted) return;
    await _esegui(() async {
      await apiDi(context).delete(_base);
      if (!mounted) return;
      _carica();
      mostraMessaggio(context, 'Ripristinato il modello predefinito');
    });
  }

  Future<void> _mostraSegnaposto() => showDialog<void>(
        context: context,
        builder: (c) => PointerInterceptor(
          child: AlertDialog(
            title: const Text('Segnaposto del modello'),
            content: SizedBox(
              width: 520,
              child: SingleChildScrollView(
                child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
                  const Text('Scritti nel modello, si sostituiscono quando si crea il verbale:'),
                  const SizedBox(height: 12),
                  for (final s in _segnaposto.entries)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 8),
                      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        SizedBox(width: 110, child: SelectableText(s.key, style: const TextStyle(fontFamily: 'monospace'))),
                        Expanded(child: Text(s.value as String)),
                      ]),
                    ),
                  const SizedBox(height: 4),
                  const Text('Il segnaposto _documenti_ va in un paragrafo a sé. Un logo già presente nel documento '
                      'importato da Word resta com\'è: per usare quello dell\'ente basta scrivere _logo_ al suo posto.'),
                ]),
              ),
            ),
            actions: [TextButton(onPressed: () => Navigator.pop(c), child: const Text('Chiudi'))],
          ),
        ),
      );

  /// Pulsante del primo salvataggio, oppure lo stato del salvataggio automatico.
  List<Widget> _statoSalvataggio(BuildContext context) {
    final errore = TextStyle(color: Theme.of(context).colorScheme.error);
    final tenue = TextStyle(color: Theme.of(context).colorScheme.onSurfaceVariant);
    if (!_automatico) {
      return [
        if (_modificato) Text(_importato ? 'Importato, non salvato' : 'Modifiche non salvate', style: errore),
        FilledButton.icon(
          onPressed: _occupato || !_modificato ? null : _salva,
          icon: const Icon(Icons.save),
          label: const Text('Salva'),
        ),
      ];
    }
    if (_salvataggioInCorso) return [Text('Salvataggio…', style: tenue)];
    if (_erroreSalvataggio) {
      return [
        Text('Salvataggio non riuscito', style: errore),
        TextButton(onPressed: _salvaAutomatico, child: const Text('Riprova')),
      ];
    }
    if (_modificato) return [Text('Modifiche da salvare…', style: tenue)];
    final ora = _salvatoIl;
    return [
      Text(ora == null ? 'Le modifiche si salvano da sole' : 'Salvato alle ${DateFormat('HH:mm').format(ora)}',
          style: tenue),
    ];
  }

  @override
  Widget build(BuildContext context) {
    super.build(context);
    return Caricamento<Map<String, dynamic>>(
      future: _stato,
      riprova: _carica,
      builder: (context, _) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            const Text('Modello del verbale di validazione della trasparenza usato da tutti gli operatori dell\'ente. '
                'Si importa da un documento Word o ODT, si controlla e ritocca qui sotto e si salva: da quel momento '
                'le modifiche si salvano da sole.'),
            const SizedBox(height: 8),
            Wrap(spacing: 8, runSpacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
              Chip(
                avatar: Icon(_personalizzato ? Icons.apartment : Icons.description_outlined, size: 18),
                label: Text(_personalizzato ? 'Modello dell\'ente' : 'Modello predefinito'),
              ),
              OutlinedButton.icon(
                onPressed: _occupato || _salvataggioInCorso ? null : _importa,
                icon: const Icon(Icons.upload_file),
                label: const Text('Importa da Word/ODT'),
              ),
              ..._statoSalvataggio(context),
              if (_personalizzato)
                TextButton.icon(
                  onPressed: _occupato || _salvataggioInCorso ? null : _ripristina,
                  icon: const Icon(Icons.restore),
                  label: const Text('Ripristina il predefinito'),
                ),
              TextButton.icon(
                onPressed: _mostraSegnaposto,
                icon: const Icon(Icons.data_object),
                label: const Text('Segnaposto'),
              ),
              if (_occupato) const SizedBox(width: 20, height: 20, child: CircularProgressIndicator(strokeWidth: 2)),
            ]),
          ]),
        ),
        Expanded(
          child: EditorDocumento(
            key: _chiaveEditor,
            controllo: _editor,
            contenuto: _html,
            onCaricato: (contenuto) => _riferimento = contenuto,
            onModifica: (contenuto) {
              if (_riferimento == null || !mounted) return;
              // Confronto sempre con il riferimento: annullando le modifiche il modello torna
              // "salvato".
              final modificato = _importato || contenuto != _riferimento;
              _versioneModifiche++;
              if (modificato != _modificato) setState(() => _modificato = modificato);
              if (modificato && _automatico) _programmaSalvataggio();
            },
          ),
        ),
      ]),
    );
  }
}
