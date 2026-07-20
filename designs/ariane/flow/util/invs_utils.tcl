# This script was written and developed by ABKGroup students at UCSD. However, the underlying commands and reports are copyrighted by Cadence.
# We thank Cadence for granting permission to share our research to help promote and foster the next generation of innovators.

################################################################################
# invs_utils.tcl
# Utility functions for Cadence Innovus database operations
# Provides the same functionality as or_utils.tcl but using Innovus dbget commands
################################################################################

# Compute a deterministic integer scaling factor from block dimensions.
# Returns an integer in [min_sf+1, max_sf-1] derived from a hash of width/height.
proc compute_scaling_factor { min_sf max_sf } {
  set lo [expr {$min_sf + 1}]
  set hi [expr {$max_sf - 1}]
  set range [expr {$hi - $lo + 1}]
  if { $range <= 0 } {
    puts "Warning: invalid scaling range \[$min_sf, $max_sf\], returning 1"
    return 1
  }
  set core_box [lindex [dbget top.fplan.coreBox] 0]
  set width [expr {[lindex $core_box 2] - [lindex $core_box 0]}]
  set height [expr {[lindex $core_box 3] - [lindex $core_box 1]}]
  set wi [expr {int($width * 1000)}]
  set hi_val [expr {int($height * 1000)}]
  set seed [expr {($wi * 73856093) ^ ($hi_val * 19349669)}]
  set seed [expr {$seed ^ ($seed >> 16)}]
  set seed [expr {abs($seed)}]
  set multiplier [expr {($seed % $range) + $lo}]
  return $multiplier
}

# Build a mapping from real master names to obfuscated names (master_0, master_1, ...).
proc build_master_mapping {} {
  set master_map [dict create]
  set counter 0
  foreach cell_ptr [dbget top.insts.cell -u] {
    set master_name [dbget ${cell_ptr}.name]
    if {![dict exists $master_map $master_name]} {
      dict set master_map $master_name "master_${counter}"
      incr counter
    }
  }
  return $master_map
}

# 1. Write all instance locations to CSV (Name,X,Y)
proc write_inst_details { file_name {sf 1} } {
  set fp [open $file_name w]
  puts $fp "Name,X,Y"
  foreach inst_ptr [dbget top.insts] {
    set name [concat {*}[dbget ${inst_ptr}.name]]
    set name [string map {\\ ""} $name]
    set llx [expr {[dbget ${inst_ptr}.box_llx] * $sf}]
    set lly [expr {[dbget ${inst_ptr}.box_lly] * $sf}]
    puts $fp "$name,$llx,$lly"
  }
  close $fp
}

# 2. Place a macro at specific coordinates with optional orientation.
# Coordinates are interpreted in scaled units; descaled here using the same
# deterministic SF that the writers used.
proc place_macro { macro_name llx lly {orient ""} {min_sf 1000} {max_sf 2000} } {
  set inst_ptr [dbget top.insts.name $macro_name -p]
  if { $inst_ptr == "" } {
    puts "Error: Macro $macro_name not found"
    return
  }
  if { $orient == "" } {
    set orient "R0"
  }

  set sf [compute_scaling_factor $min_sf $max_sf]
  set real_llx [expr {double($llx) / $sf}]
  set real_lly [expr {double($lly) / $sf}]

  # Snap to site grid relative to core origin
  set core_box [lindex [dbget top.fplan.coreBox] 0]
  set core_llx [lindex $core_box 0]
  set core_lly [lindex $core_box 1]
  set site_ptr [lindex [dbget head.sites] 0]
  set site_w [dbget ${site_ptr}.size_x]
  set site_h [dbget ${site_ptr}.size_y]
  set real_llx [expr {$core_llx + round(($real_llx - $core_llx) / $site_w) * $site_w}]
  set real_lly [expr {$core_lly + round(($real_lly - $core_lly) / $site_h) * $site_h}]

  placeInstance $macro_name $real_llx $real_lly $orient -placed
}

# 3. Write macro (hard block) details to CSV
proc write_macro_details { file_name {sf 1} {master_map {}} } {
  set fp [open $file_name w]
  puts $fp "Name,Master,X,Y,Width,Height,Orient"
  foreach inst_ptr [dbget top.insts.cell.subClass block -p2] {
    set name [concat {*}[dbget ${inst_ptr}.name]]
    set master_name [dbget ${inst_ptr}.cell.name]
    if { [dict size $master_map] > 0 && [dict exists $master_map $master_name] } {
      set master_name [dict get $master_map $master_name]
    }
    set llx [expr {[dbget ${inst_ptr}.box_llx] * $sf}]
    set lly [expr {[dbget ${inst_ptr}.box_lly] * $sf}]
    set width [expr {[dbget ${inst_ptr}.box_sizex] * $sf}]
    set height [expr {[dbget ${inst_ptr}.box_sizey] * $sf}]
    set orient [dbget ${inst_ptr}.orient]
    puts $fp "$name,$master_name,$llx,$lly,$width,$height,$orient"
  }
  close $fp
}

# 4. Write standard cell details to CSV (same format as macros)
proc write_stdcell_details { file_name {sf 1} {master_map {}} } {
  set fp [open $file_name w]
  puts $fp "Name,Master,X,Y,Width,Height,Orient"
  foreach inst_ptr [dbget top.insts.cell.subClass core -p2] {
    set name [concat {*}[dbget ${inst_ptr}.name]]
    set master_name [dbget ${inst_ptr}.cell.name]
    if { [dict size $master_map] > 0 && [dict exists $master_map $master_name] } {
      set master_name [dict get $master_map $master_name]
    }
    set llx [expr {[dbget ${inst_ptr}.box_llx] * $sf}]
    set lly [expr {[dbget ${inst_ptr}.box_lly] * $sf}]
    set width [expr {[dbget ${inst_ptr}.box_sizex] * $sf}]
    set height [expr {[dbget ${inst_ptr}.box_sizey] * $sf}]
    set orient [dbget ${inst_ptr}.orient]
    puts $fp "$name,$master_name,$llx,$lly,$width,$height,$orient"
  }
  close $fp
}

# 5. Write I/O port details to CSV (Name,X,Y)
proc write_io_details { file_name {sf 1} } {
  set fp [open $file_name w]
  puts $fp "Name,X,Y"
  foreach term_ptr [dbget top.terms] {
    set name [concat {*}[dbget ${term_ptr}.name]]
    set pt [dbget ${term_ptr}.pt]
    if { $pt != "" } {
      set x [expr {[lindex $pt 0 0] * $sf}]
      set y [expr {[lindex $pt 0 1] * $sf}]
      puts $fp "$name,$x,$y"
    }
  }
  close $fp
}

# 6. Write die/core/site dimensions to CSV
proc write_floorplan_details { file_name {sf 1} } {
  set fp [open $file_name w]
  puts $fp "Type,llx,lly,urx,ury,width,height"

  # For rectlinear dies there will be more than one box so, we will report all
  # the boxes as die_1, die_2 etc and core_1, core_2 etc. For rectangular dies
  # there will be only one box and it will be reported as die_1 and core_1.
  # Die area
  set i 0
  foreach die_box [lindex [dbget top.fplan.boxes] 0] {
    set die_llx [expr {[lindex $die_box 0] * $sf}]
    set die_lly [expr {[lindex $die_box 1] * $sf}]
    set die_urx [expr {[lindex $die_box 2] * $sf}]
    set die_ury [expr {[lindex $die_box 3] * $sf}]
    set die_width [expr {$die_urx - $die_llx}]
    set die_height [expr {$die_ury - $die_lly}]
    puts $fp "die_$i,$die_llx,$die_lly,$die_urx,$die_ury,$die_width,$die_height"
    incr i
  }

  set i 0
  initCoreRow
  foreach core_box [dbShape [dbget top.fplan.boxes] AND [dbget top.fplan.rows.box] -output rect] {
    # Core area
    set core_llx [expr {[lindex $core_box 0] * $sf}]
    set core_lly [expr {[lindex $core_box 1] * $sf}]
    set core_urx [expr {[lindex $core_box 2] * $sf}]
    set core_ury [expr {[lindex $core_box 3] * $sf}]
    set core_width [expr {$core_urx - $core_llx}]
    set core_height [expr {$core_ury - $core_lly}]
    puts $fp "core_$i,$core_llx,$core_lly,$core_urx,$core_ury,$core_width,$core_height"
    incr i
  }

  # Site dimensions (obfuscate site names with local counter)
  set sites_seen [dict create]
  set site_counter 0
  foreach site_ptr [dbget head.sites] {
    set site_name [dbget ${site_ptr}.name]
    if {![dict exists $sites_seen $site_name]} {
      dict set sites_seen $site_name 1
      set site_width [expr {[dbget ${site_ptr}.size_x] * $sf}]
      set site_height [expr {[dbget ${site_ptr}.size_y] * $sf}]
      puts $fp "site_${site_counter},,,,$site_width,$site_height"
      incr site_counter
    }
  }
  close $fp
}

# 7. Write master cell pin locations to CSV
proc write_master_pin_details { file_name {sf 1} {master_map {}} } {
  set fp [open $file_name w]
  puts $fp "Master,Pin,X,Y"

  foreach cell_ptr [dbget top.insts.cell -u] {
    set master_name [dbget ${cell_ptr}.name]
    set display_name $master_name
    if { [dict size $master_map] > 0 && [dict exists $master_map $master_name] } {
      set display_name [dict get $master_map $master_name]
    }
    foreach term_ptr [dbget ${cell_ptr}.terms] {
      set pin_name [concat {*}[dbget ${term_ptr}.name]]
      set x [expr {[dbget ${term_ptr}.pt_x] * $sf}]
      set y [expr {[dbget ${term_ptr}.pt_y] * $sf}]
      puts $fp "$display_name,$pin_name,$x,$y"
    }
  }
  close $fp
}

# 8. Write signal net connectivity to CSV
proc write_net_details { file_name } {
  set fp [open $file_name w]

  foreach net_ptr [dbget top.nets] {
    set net_type [dbget ${net_ptr}.isPwrOrGnd]
    if { $net_type == 1 } {
      continue
    }

    set net_name [concat {*}[dbget ${net_ptr}.name]]
    set driver ""
    set sinks {}

    # Process instance terminals
    foreach iterm_ptr [dbget ${net_ptr}.instTerms -e] {
      set inst_ptr [dbget ${iterm_ptr}.inst]
      set inst_name [concat {*}[dbget ${inst_ptr}.name]]
      set pin_name [concat {*}[dbget ${iterm_ptr}.cellTerm.name]]
      set direction [dbget ${iterm_ptr}.isOutput]

      if { $direction == 1 } {
        if { $driver == "" } {
          set driver "$inst_name $pin_name"
        }
      } else {
        lappend sinks "$inst_name $pin_name"
      }
    }

    # Process block terminals (I/O ports)
    foreach term_ptr [dbget ${net_ptr}.terms -e] {
      set io_name [concat {*}[dbget ${term_ptr}.name]]
      set direction [dbget ${term_ptr}.direction]

      if { $direction == "input" } {
        if { $driver == "" } {
          set driver "$io_name _IO_"
        }
      } else {
        lappend sinks "$io_name _IO_"
      }
    }

    if { $driver != "" || [llength $sinks] > 0 } {
      set line "$net_name,$driver"
      foreach sink $sinks {
        append line ",$sink"
      }
      puts $fp $line
    }
  }
  close $fp
}

# 9. Write master cell dimensions to CSV
proc write_master_dimensions { file_name {sf 1} {master_map {}} } {
  set fp [open $file_name w]
  puts $fp "Master,Width,Height"
  set masters_seen [dict create]

  foreach inst_ptr [dbget top.insts] {
    set cell_ptr [dbget ${inst_ptr}.cell]
    set master_name [dbget ${cell_ptr}.name]

    if {![dict exists $masters_seen $master_name]} {
      dict set masters_seen $master_name 1
      set display_name $master_name
      if { [dict size $master_map] > 0 && [dict exists $master_map $master_name] } {
        set display_name [dict get $master_map $master_name]
      }
      set width [expr {[dbget ${cell_ptr}.size_x] * $sf}]
      set height [expr {[dbget ${cell_ptr}.size_y] * $sf}]
      puts $fp "$display_name,$width,$height"
    }
  }
  close $fp
}


proc write_all_details { output_dir {min_sf 1000} {max_sf 2000} } {
  ## Check if output directory exists
  if { ![file exists ${output_dir}] } {
    file mkdir ${output_dir}
  }

  # Compute scaling factor from core dimensions
  set sf [compute_scaling_factor $min_sf $max_sf]

  # Build master name mapping
  set master_map [build_master_mapping]

  set design_name [dbget top.name]
  ## Write Instance details
  puts "Writing Instance details"
  write_inst_details "${output_dir}/${design_name}_inst.csv" $sf
  puts "Writing Macro details"
  write_macro_details "${output_dir}/${design_name}_macro.csv" $sf $master_map
  puts "Writing Standard Cell details"
  write_stdcell_details "${output_dir}/${design_name}_stdcell.csv" $sf $master_map
  puts "Writing IO details"
  write_io_details "${output_dir}/${design_name}_io.csv" $sf
  puts "Writing Floorplan details"
  write_floorplan_details "${output_dir}/${design_name}_floorplan.csv" $sf
  puts "Writing Master Pin details"
  write_master_pin_details "$output_dir/${design_name}_master_pin.csv" $sf $master_map
  puts "Writing Net details"
  write_net_details "$output_dir/${design_name}_net.csv"
  puts "Writing Master dimensions"
  write_master_dimensions "$output_dir/${design_name}_master.csv" $sf $master_map
  puts "All details written successfully (scaling factor: $sf)"
}
