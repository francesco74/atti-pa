import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:pointer_interceptor/pointer_interceptor.dart';
import 'package:provider/provider.dart';

import '../stato/auth_state.dart';
import 'admin/admin_page.dart';
import 'admin/verbale_trasparenza.dart';
import 'anticorruzione/anticorruzione_page.dart';
import 'performance/performance_page.dart';
import 'ricerche/ricerche_page.dart';
import 'assistente/assistente_page.dart';
import 'atti_page.dart';
import 'comuni.dart';
import 'home_page.dart';
import 'logo_ente.dart';
import 'strumenti/strumenti_page.dart';
import 'trasparenza/result_manager.dart';
import 'trasparenza/trasparenza_page.dart';

class _Voce {
  const _Voce(this.etichetta, this.icona, this.pagina);

  final String etichetta;
  final IconData icona;
  final Widget pagina;
}

class HomeShell extends StatefulWidget {
  const HomeShell({super.key, required this.utente});

  final Utente utente;

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  int _indice = 0;

  /// Scheda da aprire nella voce scelta (dalla Home, es. "Controllo atti" in "Atti").
  String? _scheda;

  /// Cambia a ogni selezione del menu: la pagina viene ricreata e ricarica i dati.
  int _generazione = 0;

  /// Le pagine aperte dalla voce del menu (dettagli, editor): stanno nell'area dei contenuti,
  /// con il menu sempre visibile.
  _PagineAperte _pagine = _PagineAperte();

  /// La chat dell'assistente sta qui: resta cambiando voce del menu e si perde all'uscita.
  final _conversazione = ConversazioneAssistente();

  @override
  void dispose() {
    _conversazione.dispose();
    super.dispose();
  }

  Future<void> _seleziona(int i, {String? scheda}) async {
    if (!await _puoiLasciare()) return;
    setState(() {
      _indice = i;
      _scheda = scheda;
      _generazione++;
      _pagine = _PagineAperte();
    });
  }

  /// La pagina della trasparenza può avere un documento non salvato nell'editor: quelli già
  /// salvati si aggiornano da soli, per gli altri si chiede conferma. Lo stesso per il modello
  /// del verbale aperto nell'amministrazione (si salva da solo quando è già quello dell'ente).
  Future<bool> _puoiLasciare() async {
    // una pagina aperta con modifiche da confermare (es. un editor) chiede lei cosa fare; se
    // si esce, si resta sulla voce e il menu si può cliccare di nuovo
    if (_pagine.rotte.any((r) => r.popDisposition == RoutePopDisposition.doNotPop)) {
      await _pagine.navigator?.maybePop();
      return false;
    }
    await ResultManager.salvaModifiche?.call();
    await VerbaleTrasparenzaPage.salvaModifiche?.call();
    if ((ResultManager.modificheNonSalvate?.call() ?? false) &&
        mounted &&
        !await conferma(
          context,
          'Modifiche non salvate',
          'Il documento aperto nei risultati della trasparenza non è salvato: lasciando la pagina andrà perso.',
        )) {
      return false;
    }
    if ((VerbaleTrasparenzaPage.modificheNonSalvate?.call() ?? false) &&
        mounted &&
        !await conferma(
          context,
          'Modifiche non salvate',
          'Il modello del verbale della trasparenza ha modifiche non salvate: lasciando la pagina andranno perse.',
        )) {
      return false;
    }
    return true;
  }

  List<_Voce> get _voci {
    final u = widget.utente;
    final redazione = u.modulo('redazione'); // redazione e controllo degli atti
    final trasparenza = u.modulo('trasparenza'); // verifica di Amministrazione Trasparente
    final anticorruzione = u.modulo('anticorruzione'); // mappatura dei processi e rischi corruttivi
    final performance = u.modulo('performance'); // obiettivi del PIAO per struttura
    final assistente = u.modulo('assistente'); // chat con l'LLM, per tutti gli utenti dell'ente
    // ricerche registrate e feedback: oggi ci sono solo quelle della mappatura e dei procedimenti
    // (questi anche con la sola trasparenza)
    final ricerche = (anticorruzione || trasparenza) && u.isAnalisiRicerche;
    final moduli = [
      // bozze, libreria normativa, controllo e modelli: schede della stessa voce
      if (redazione && AttiPage.schede(u).isNotEmpty)
        _Voce('Atti', Icons.description_outlined, AttiPage(utente: u, scheda: _scheda)),
      if (trasparenza && u.isTrasparenza) const _Voce('Trasparenza', Icons.visibility_outlined, TrasparenzaPage()),
      if (anticorruzione && u.isAnticorruzione)
        const _Voce('Anticorruzione', Icons.shield_outlined, AnticorruzionePage()),
      if (performance && u.isPerformance) const _Voce('Performance', Icons.flag_outlined, PerformancePage()),
      if (assistente)
        _Voce('Assistente', Icons.chat_outlined, AssistentePage(conversazione: _conversazione)),
      if (ricerche) const _Voce('Ricerche e feedback', Icons.manage_search, RicerchePage()),
      // per tutti gli utenti, qualunque modulo abbia l'ente (es. da PDF a documento modificabile)
      const _Voce('Strumenti', Icons.build_outlined, StrumentiPage()),
      if (u.isAdmin) const _Voce('Amministrazione', Icons.admin_panel_settings, AdminPage()),
    ];
    // la pagina iniziale, aperta dopo l'accesso: da lì si va ai moduli
    return [
      _Voce('Home', Icons.home_outlined, HomePage(
        utente: u,
        moduli: [for (final m in moduli) (m.etichetta, m.icona)],
        onApri: (etichetta, scheda) =>
            _seleziona(moduli.indexWhere((m) => m.etichetta == etichetta) + 1, scheda: scheda),
      )),
      ...moduli,
    ];
  }

  /// Testo per l'assistenza configurato dall'ente.
  void _assistenza() => showDialog<void>(
        context: context,
        builder: (c) => PointerInterceptor(
          child: AlertDialog(
            title: const Text('Assistenza'),
            content: SizedBox(width: 480, child: TestoAssistenza(widget.utente.ente.assistenza!)),
            actions: [TextButton(onPressed: () => Navigator.pop(c), child: const Text('Chiudi'))],
          ),
        ),
      );

  /// Cambio della password (solo utenti dell'app: quelle di dominio si cambiano in AD).
  Future<void> _cambiaPassword() async {
    final attuale = TextEditingController();
    final nuova = TextEditingController();
    final ripeti = TextEditingController();
    final auth = context.read<AuthState>();
    String? errore;
    var salvataggio = false;
    // il cambio lo fa la finestra, che si chiude solo se riesce (una password sbagliata si corregge lì)
    final ok = await showDialog<bool>(
      context: context,
      // PointerInterceptor: la finestra può aprirsi sopra l'editor della trasparenza (un
      // iframe), che altrimenti riceverebbe i clic
      builder: (c) => LiberaAllaFine([attuale, nuova, ripeti], child: PointerInterceptor(child: StatefulBuilder(
          builder: (c, aggiorna) => AlertDialog(
        title: const Text('Cambia la password'),
        content: SizedBox(
          width: 380,
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            TextField(controller: attuale, obscureText: true, decoration: const InputDecoration(labelText: 'Password attuale')),
            TextField(
              controller: nuova,
              obscureText: true,
              decoration: InputDecoration(
                labelText: 'Nuova password',
                helperText: aiutoPassword(amministratore: widget.utente.isAdmin),
                helperMaxLines: 2,
              ),
            ),
            TextField(controller: ripeti, obscureText: true, decoration: const InputDecoration(labelText: 'Ripeti la nuova password')),
            if (errore != null)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: Text(errore!, style: TextStyle(color: Theme.of(c).colorScheme.error)),
              ),
          ]),
        ),
        actions: [
          TextButton(onPressed: salvataggio ? null : () => Navigator.pop(c, false), child: const Text('Annulla')),
          FilledButton(
            onPressed: salvataggio
                ? null
                : () async {
                    if (nuova.text != ripeti.text) return aggiorna(() => errore = 'Le due password nuove non coincidono');
                    if (await salvaDallaFinestra(c, () => auth.cambiaPassword(attuale.text, nuova.text),
                            (e, s) => aggiorna(() => (errore, salvataggio) = (e, s))) &&
                        c.mounted) {
                      Navigator.pop(c, true);
                    }
                  },
            child: const Text('Cambia'),
          ),
        ],
      )))),
    );
    if (ok == true && mounted) mostraMessaggio(context, 'Password cambiata: le altre sessioni sono state chiuse');
  }

  String _iniziale(String nome) => nome.isEmpty ? '?' : nome.substring(0, 1).toUpperCase();

  /// Settore e decreto di incarico dell'utente (precompilano gli atti) e struttura
  /// organizzativa: questa si sceglie una sola volta, poi la cambia l'amministratore.
  Future<void> _profilo() async {
    final utente = context.read<AuthState>().utente ?? widget.utente;
    final ufficio = TextEditingController(text: utente.ufficio ?? '');
    final decreto = TextEditingController(text: utente.decretoIncarico ?? '');
    var strutture = const <Map<String, dynamic>>[];
    try {
      strutture = ((await apiDi(context).get('/api/v1/ente/strutture')) as List).cast<Map<String, dynamic>>();
    } catch (_) {
      // senza l'elenco la struttura non si sceglie; il resto del profilo si modifica
    }
    if (!mounted) return;
    String nome(Map<String, dynamic> s) => '${s['codice']} - ${s['descrizione']}';
    final assegnata = strutture.where((s) => s['id'] == utente.strutturaId).firstOrNull;
    String? scelta;
    final auth = context.read<AuthState>();
    String? errore;
    var salvataggio = false;
    final ok = await showDialog<bool>(
      context: context,
      // PointerInterceptor: come sopra, la finestra può aprirsi sopra l'editor della trasparenza
      builder: (c) => LiberaAllaFine([ufficio, decreto], child: PointerInterceptor(child: StatefulBuilder(builder: (c, aggiorna) => AlertDialog(
        title: const Text('Il mio profilo'),
        content: SizedBox(
          width: 420,
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            ListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(utente.nomeCompleto),
              subtitle: Text(utente.username),
            ),
            if (utente.strutturaId != null)
              InputDecorator(
                decoration: const InputDecoration(
                  labelText: 'Struttura organizzativa',
                  helperText: 'Per cambiarla rivolgiti all\'amministratore.',
                ),
                child: Text(assegnata == null ? 'Assegnata' : nome(assegnata)),
              )
            else if (strutture.isNotEmpty)
              DropdownButtonFormField<String?>(
                initialValue: scelta,
                isExpanded: true,
                decoration: const InputDecoration(
                  labelText: 'Struttura organizzativa',
                  helperText: 'Si sceglie una sola volta: per cambiarla poi serve l\'amministratore.',
                  helperMaxLines: 2,
                ),
                items: [
                  const DropdownMenuItem(value: null, child: Text('Non indicata')),
                  for (final s in strutture.where((s) => s['attiva'] == true))
                    DropdownMenuItem(value: s['id'] as String, child: Text(nome(s), overflow: TextOverflow.ellipsis)),
                ],
                onChanged: (v) => aggiorna(() => scelta = v),
              ),
            const SizedBox(height: 12),
            TextField(
              controller: ufficio,
              decoration: const InputDecoration(
                labelText: 'Settore',
                helperText: 'Usato per precompilare gli atti. Se in Active Directory è indicato il '
                    'reparto, all\'accesso viene aggiornato da lì.',
                helperMaxLines: 3,
              ),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: decreto,
              decoration: const InputDecoration(
                labelText: 'Decreto di conferimento dell\'incarico',
                hintText: 'del Sindaco n. 12 del 3 gennaio 2026',
                helperText: 'Richiamato negli atti per la competenza ad adottarli (art. 107 TUEL).',
                helperMaxLines: 2,
              ),
            ),
            if (errore != null)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: Text(errore!, style: TextStyle(color: Theme.of(c).colorScheme.error)),
              ),
          ]),
        ),
        actions: [
          TextButton(onPressed: salvataggio ? null : () => Navigator.pop(c, false), child: const Text('Annulla')),
          FilledButton(
            onPressed: salvataggio
                ? null
                : () async {
                    if (await salvaDallaFinestra(
                            c,
                            () => auth.aggiornaProfilo(
                                ufficio: ufficio.text.trim(), decretoIncarico: decreto.text.trim(), strutturaId: scelta),
                            (e, s) => aggiorna(() => (errore, salvataggio) = (e, s))) &&
                        c.mounted) {
                      Navigator.pop(c, true);
                    }
                  },
            child: const Text('Salva'),
          ),
        ],
      )))),
    );
    if (ok == true && mounted) mostraMessaggio(context, 'Profilo aggiornato');
  }

  @override
  Widget build(BuildContext context) {
    final voci = _voci;
    final indice = _indice.clamp(0, voci.length - 1);
    final misura = MediaQuery.sizeOf(context);
    final menu = MenuPrincipale.scegli(misura, voci.length);
    final logo = context.select<AuthState, Uint8List?>((a) => a.logo);

    final menuUtente = PopupMenuButton<String>(
      tooltip: widget.utente.nomeCompleto,
      icon: CircleAvatar(child: Text(_iniziale(widget.utente.nomeCompleto))),
      // PointerInterceptor: il menu può aprirsi sopra l'editor della trasparenza (un
      // iframe), che altrimenti riceverebbe i clic
      itemBuilder: (_) => [
        PopupMenuItem(
          enabled: false,
          child: PointerInterceptor(
            child: Text('${widget.utente.nomeCompleto}'
                '${widget.utente.ruoli.isEmpty ? '' : '\n${widget.utente.ruoli.join(', ')}'}'
                '\n${widget.utente.ente.nome}'
                '${widget.utente.ufficio != null ? '\n${widget.utente.ufficio}' : ''}'),
          ),
        ),
        for (final (valore, testo) in [
          ('profilo', 'Il mio profilo'),
          if (widget.utente.ente.assistenza != null) ('assistenza', 'Assistenza'),
          if (widget.utente.locale) ('password', 'Cambia la password'),
          ('informazioni', 'Informazioni e licenza'),
          ('esci', 'Esci'),
        ])
          PopupMenuItem(
            value: valore,
            padding: EdgeInsets.zero,
            child: PointerInterceptor(
              child: Container(
                height: 48,
                padding: const EdgeInsets.symmetric(horizontal: 16),
                alignment: Alignment.centerLeft,
                child: Text(testo),
              ),
            ),
          ),
      ],
      onSelected: (v) async {
        if (v == 'esci' && await _puoiLasciare() && context.mounted) context.read<AuthState>().logout();
        if (v == 'profilo') _profilo();
        if (v == 'assistenza') _assistenza();
        if (v == 'password') _cambiaPassword();
        if (v == 'informazioni' && context.mounted) mostraInformazioni(context);
      },
    );

    // Solo la pagina selezionata, con una chiave nuova a ogni selezione: niente dati vecchi
    final contenuto = Navigator(
      key: ValueKey(_generazione),
      observers: [_pagine],
      onGenerateRoute: (impostazioni) => MaterialPageRoute(settings: impostazioni, builder: (_) => voci[indice].pagina),
    );

    if (menu == MenuPrincipale.laterale || menu == MenuPrincipale.lateraleIcone) {
      return Scaffold(
        body: Row(children: [
          // il logo in alto e il menu utente in basso; le voci ci stanno tutte (altrimenti
          // menu hamburger, vedi MenuPrincipale)
          NavigationRail(
            selectedIndex: indice,
            onDestinationSelected: _seleziona,
            labelType: menu == MenuPrincipale.laterale ? NavigationRailLabelType.all : NavigationRailLabelType.none,
            leadingAtTop: true,
            trailingAtBottom: true,
            leading: Padding(
              padding: const EdgeInsets.symmetric(vertical: 12),
              child: Tooltip(message: widget.utente.ente.nome, child: IconaEnte(logo: logo)),
            ),
            trailing: Padding(padding: const EdgeInsets.only(bottom: 16), child: menuUtente),
            destinations: [
              for (final v in voci)
                NavigationRailDestination(icon: Tooltip(message: v.etichetta, child: Icon(v.icona)), label: Text(v.etichetta)),
            ],
          ),
          const VerticalDivider(width: 1),
          Expanded(child: contenuto),
        ]),
      );
    }
    final hamburger = menu == MenuPrincipale.hamburger;
    return Scaffold(
      appBar: AppBar(
        // con il menu hamburger il logo dell'ente è in cima al pannello delle voci
        leading: hamburger ? null : Padding(padding: const EdgeInsets.all(10), child: IconaEnte(logo: logo)),
        title: Text(voci[indice].etichetta),
        actions: [menuUtente],
      ),
      drawer: hamburger ? _pannelloVoci(voci, indice, logo) : null,
      body: contenuto,
      bottomNavigationBar: hamburger || voci.length < 2
          ? null
          : NavigationBar(
              labelBehavior: menu == MenuPrincipale.inBasso ? null : NavigationDestinationLabelBehavior.alwaysHide,
              selectedIndex: indice,
              onDestinationSelected: _seleziona,
              destinations: [
                for (final v in voci) NavigationDestination(icon: Icon(v.icona), label: v.etichetta),
              ],
            ),
    );
  }

  /// Il pannello del menu hamburger: tutte le voci, con icona e nome, quella aperta evidenziata.
  Widget _pannelloVoci(List<_Voce> voci, int indice, Uint8List? logo) => Drawer(
        // PointerInterceptor: il pannello può aprirsi sopra l'editor della trasparenza (un
        // iframe), che altrimenti riceverebbe i clic
        child: PointerInterceptor(
          child: Builder(
            builder: (context) => ListView(padding: EdgeInsets.zero, children: [
              SafeArea(
                bottom: false,
                child: Padding(
                  padding: const EdgeInsets.fromLTRB(16, 16, 16, 8),
                  child: Row(children: [
                    IconaEnte(logo: logo),
                    const SizedBox(width: 12),
                    Expanded(child: Text(widget.utente.ente.nome, style: Theme.of(context).textTheme.titleMedium)),
                  ]),
                ),
              ),
              const Divider(),
              for (final (i, v) in voci.indexed)
                ListTile(
                  leading: Icon(v.icona),
                  title: Text(v.etichetta),
                  selected: i == indice,
                  onTap: () {
                    Scaffold.of(context).closeDrawer();
                    _seleziona(i);
                  },
                ),
            ]),
          ),
        ),
      );
}

/// Come si mostra il menu principale, secondo lo spazio: le barre solo se tutte le voci ci
/// stanno, altrimenti il menu hamburger con tutte le voci (nessuna più importante delle altre).
enum MenuPrincipale {
  laterale, // barra a sinistra con le etichette (schermi larghi)
  lateraleIcone, // barra a sinistra con le sole icone (il nome al passaggio del mouse)
  inBasso, // barra in basso con le etichette (schermi stretti)
  inBassoIcone, // barra in basso con le sole icone
  hamburger; // icona nella barra in alto, voci in un pannello laterale

  // misure della NavigationRail con il font Roboto (test di layout in home_shell_test.dart)
  static const _fissaLaterale = 136.0; // logo dell'ente in alto, menu utente in basso
  static const _voceConEtichetta = 64.0;
  static const _voceIcona = 44.0;
  static const _margine = 8.0;
  // larghezza per voce nella barra in basso: con il nome, sola icona (sotto: hamburger)
  static const _larghezzaConEtichetta = 100.0;
  static const _larghezzaIcona = 64.0;

  static MenuPrincipale scegli(Size misura, int voci) {
    if (misura.width >= 900) {
      final disponibile = misura.height - _fissaLaterale - _margine;
      if (voci * _voceConEtichetta <= disponibile) return laterale;
      if (voci * _voceIcona <= disponibile) return lateraleIcone;
      return hamburger;
    }
    final perVoce = misura.width / voci;
    if (perVoce >= _larghezzaConEtichetta && misura.width >= 700) return inBasso;
    if (perVoce >= _larghezzaIcona) return inBassoIcone;
    return hamburger;
  }
}

/// Tiene l'elenco delle pagine aperte nell'area dei contenuti.
class _PagineAperte extends NavigatorObserver {
  final rotte = <Route<dynamic>>[];

  @override
  void didPush(Route<dynamic> route, Route<dynamic>? previousRoute) => rotte.add(route);
  @override
  void didPop(Route<dynamic> route, Route<dynamic>? previousRoute) => rotte.remove(route);
  @override
  void didRemove(Route<dynamic> route, Route<dynamic>? previousRoute) => rotte.remove(route);
  @override
  void didReplace({Route<dynamic>? newRoute, Route<dynamic>? oldRoute}) {
    rotte.remove(oldRoute);
    if (newRoute != null) rotte.add(newRoute);
  }
}
