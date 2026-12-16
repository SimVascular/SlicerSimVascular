/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#ifndef __vtkMRMLMarkupsEllipseNode_h
#define __vtkMRMLMarkupsEllipseNode_h

#include <vtkMRMLMarkupsNode.h>

#include "vtkSlicerEllipseModuleMRMLExport.h"

/**
 * @class   vtkMRMLMarkupsEllipseNode
 * @brief   Markups node defining an ellipse from 3 control points: center (p0),
 *          a first axis point (p1), and a second axis point (p2). p1 and p2 are
 *          used as 2 conjugate semi-diameters of the ellipse (not necessarily
 *          perpendicular): P(t) = center + (p1-center)*cos(t) + (p2-center)*sin(t).
 *          The ellipse's plane orientation is not determined by the control points
 *          alone and is stored separately as Normal (node coordinates), captured by
 *          vtkSlicerEllipseWidget from the view the ellipse was placed in.
 */
//-----------------------------------------------------------------------------
class VTK_SLICER_ELLIPSE_MODULE_MRML_EXPORT vtkMRMLMarkupsEllipseNode : public vtkMRMLMarkupsNode
{
public:
  static vtkMRMLMarkupsEllipseNode* New();
  vtkTypeMacro(vtkMRMLMarkupsEllipseNode, vtkMRMLMarkupsNode);
  void PrintSelf(ostream& os, vtkIndent indent) override;

  //--------------------------------------------------------------------------------
  // MRMLNode methods
  //--------------------------------------------------------------------------------
  const char* GetIcon() override { return ":/Icons/MarkupsGeneric.png"; }
  const char* GetAddIcon() override { return ":/Icons/MarkupsGenericMouseModePlace.png"; }
  const char* GetPlaceAddIcon() override { return ":/Icons/MarkupsGenericMouseModePlaceAdd.png"; }

  vtkMRMLNode* CreateNodeInstance() override;
  /// Get node XML tag name (like Volume, Model)
  const char* GetNodeTagName() override { return "MarkupsEllipse"; }

  /// Get markup type internal name
  const char* GetMarkupType() override { return "Ellipse"; }

  /// Get markup short name
  std::string GetDefaultNodeNamePrefix() override { return vtkMRMLTr("vtkMRMLMarkupsEllipseNode", "E"); }

  /// \sa vtkMRMLNode::CopyContent
  vtkMRMLCopyContentDefaultMacro(vtkMRMLMarkupsEllipseNode);

  //--------------------------------------------------------------------------------
  // Ellipse geometry
  //--------------------------------------------------------------------------------

  /// Center of the ellipse (control point 0), in node coordinates.
  void GetCenter(double center[3]);
  /// Center of the ellipse (control point 0), in world coordinates.
  void GetCenterWorld(double center[3]);

  /// First conjugate semi-diameter vector (control point 1 minus center), in world
  /// coordinates. Its length is the "radius-1" measurement.
  void GetAxis1VectorWorld(double v[3]);
  /// Second conjugate semi-diameter vector (control point 2 minus center), in world
  /// coordinates. Its length is the "radius-2" measurement.
  void GetAxis2VectorWorld(double v[3]);

  /// Normal of the plane the ellipse lies in, in node coordinates. Not derived from
  /// the control points; set explicitly, typically captured from the view the
  /// ellipse was placed in.
  void GetNormal(double normal[3]);
  void SetNormal(const double normal[3]);
  void SetNormal(double x, double y, double z);

  /// Normal of the plane the ellipse lies in, in world coordinates.
  void GetNormalWorld(double normal[3]);
  void SetNormalWorld(const double normal[3]);

protected:
  vtkMRMLMarkupsEllipseNode();
  ~vtkMRMLMarkupsEllipseNode() override;
  vtkMRMLMarkupsEllipseNode(const vtkMRMLMarkupsEllipseNode&);
  void operator=(const vtkMRMLMarkupsEllipseNode&);

  double Normal[3] = { 0.0, 0.0, 1.0 };

private:
};

#endif
