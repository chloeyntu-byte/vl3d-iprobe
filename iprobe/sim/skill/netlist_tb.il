; Netlist a testbench without running it. Every view is opened read-only.
; ipSpec is set by the caller: list(nil 'lib .. 'cell .. 'view .. 'test .. 'project .. 'info ..)
; Lines "KEY value" are written to the info file.

ipOut = nil

procedure(ipSay(key value)
  fprintf(ipOut "%s %s\n" key if(stringp(value) value sprintf(nil "%L" value))))

procedure(ipHasView(lib cell view) ddGetObj(lib cell view) != nil)

procedure(ipTests(s db)
  setof(x maeGetSetup(?typeName "tests" ?session s) axlGetEnabled(axlGetTest(db x))))

procedure(ipHasTran(s test)
  let((r) r = car(errset(maeGetEnabledAnalysis(test ?session s) nil))
    exists(a r equal(sprintf(nil "%s" a) "tran"))))

procedure(ipMaestro()
  let((s db tests test ok result ts)
    s = maeOpenSetup(ipSpec->lib ipSpec->cell ipSpec->view ?mode "r")
    if(s == nil then ipSay("ERROR" "the maestro view cannot be opened") nil
    else
      db = axlGetMainSetupDB(s)
      tests = ipTests(s db)
      foreach(x tests ipSay("TESTNAME" x))
      test = if(ipSpec->test ipSpec->test car(setof(x tests ipHasTran(s x))) || car(tests))
      cond(
        (tests == nil ipSay("ERROR" "the maestro view has no enabled test"))
        (!member(test maeGetSetup(?typeName "tests" ?session s))
          ipSay("ERROR" sprintf(nil "there is no test %s" test)))
        (t
          ipSay("TEST" test)
          ts = maeGetTestSession(test ?session s)
          ipSay("DESIGN" sprintf(nil "%s %s %s" asiGetDesignLibName(ts) asiGetDesignCellName(ts) asiGetDesignViewName(ts)))
          result = errset(asiCreateNetlist(ts) t)
          ok = car(result) != nil
          if(ok ipSay("NETLISTDIR" asiGetNetlistDir(ts))
            ipSay("ERROR" sprintf(nil "netlisting failed: %L" errset.errset)))))
      errset(maeCloseSession(?session s ?forceClose t))
      ok)))

procedure(ipOcean()
  let((result)
    simulator('spectre)
    if(design(ipSpec->lib ipSpec->cell ipSpec->view "r") == nil then
      ipSay("ERROR" "the design cannot be opened") nil
    else
      resultsDir(strcat(ipSpec->project "/results"))
      result = errset(createNetlist(?recreateAll t ?display nil) t)
      if(car(result) then
        ipSay("NETLISTDIR" asiGetNetlistDir(asiGetCurrentSession())) t
      else
        ipSay("ERROR" sprintf(nil "netlisting failed: %L" errset.errset)) nil))))

procedure(ipRun()
  let((view ok)
    ipOut = outfile(ipSpec->info "w")
    unless(ipOut error("cannot write the info file"))
    envSetVal("asimenv.startup" "projectDir" 'string ipSpec->project)
    cond(
      (ddGetObj(ipSpec->lib) == nil ipSay("ERROR" sprintf(nil "library %s is not in cds.lib" ipSpec->lib)))
      (ddGetObj(ipSpec->lib ipSpec->cell) == nil
        ipSay("ERROR" sprintf(nil "there is no cell %s in library %s" ipSpec->cell ipSpec->lib)))
      (ipSpec->view && !ipHasView(ipSpec->lib ipSpec->cell ipSpec->view)
        ipSay("ERROR" sprintf(nil "%s/%s has no view %s; views: %L" ipSpec->lib ipSpec->cell ipSpec->view
          ddGetObj(ipSpec->lib ipSpec->cell)~>views~>name)))
      (t
        view = ipSpec->view
        unless(view
          view = cond((ipHasView(ipSpec->lib ipSpec->cell "maestro") "maestro")
                      (ipHasView(ipSpec->lib ipSpec->cell "config") "config")
                      (t "schematic")))
        ipSpec->view = view
        ipSay("VIEW" view)
        ipSay("VIEWPATH" ddGetObj(ipSpec->lib ipSpec->cell view)~>readPath)
        ok = if(isFile(strcat(ddGetObj(ipSpec->lib ipSpec->cell view)~>readPath "/maestro.sdb"))
                ipMaestro() ipOcean())
        when(ok ipSay("DONE" "t"))))
    close(ipOut)))
